"""Run camera capture, MediaPipe Hands, ORCA control, and MJPEG serving on Pi."""

from __future__ import annotations

import argparse
import json
import os
import signal
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from typing import Optional

import cv2
import mediapipe as mp
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

from hand_vision.hand_pose import (
    ExponentialSmoother,
    fit_vision_calibration,
    landmarks_to_joint_targets,
    landmarks_to_measurements,
    load_thumb_closed_pose,
    load_vision_calibration,
    save_vision_calibration,
)


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class SharedState:
    def __init__(self, diagnostic_log_path=None):
        self.lock = threading.Lock()
        self.frame = None
        self.calibration_request = None
        self.diagnostic_log_path = diagnostic_log_path
        self.diagnostic_landmarks = None
        self.status = {
            "running": True,
            "hands": 0,
            "handedness": None,
            "selected_handedness": None,
            "fps": 0.0,
            "hand_enabled": False,
            "torque_enabled": False,
            "target_positions": None,
            "pose_diagnostics": None,
            "calibration_mode": False,
            "calibration_stage": None,
            "calibration_samples": 0,
            "calibration_target": 45,
            "calibration_open_ready": False,
            "calibration_closed_ready": False,
            "calibration_message": None,
            "diagnostic_capture_count": 0,
            "diagnostic_message": None,
            "last_error": None,
        }

    def update(self, frame, **status):
        with self.lock:
            self.frame = frame
            if "diagnostic_landmarks" in status:
                self.diagnostic_landmarks = status.pop("diagnostic_landmarks")
            self.status.update(status)

    def snapshot(self):
        with self.lock:
            return self.frame, dict(self.status)

    def update_status(self, **status):
        with self.lock:
            self.status.update(status)

    def request_calibration(self, action):
        with self.lock:
            if not self.status["calibration_mode"]:
                return False
            self.calibration_request = action
            return True

    def take_calibration_request(self):
        with self.lock:
            action = self.calibration_request
            self.calibration_request = None
            return action

    def capture_diagnostic(self, label):
        with self.lock:
            if not self.status.get("pose_diagnostics") or not self.status.get("target_positions"):
                return False, "No selected hand is currently available"
            record = {
                "timestamp": time.time(),
                "label": label,
                "handedness": self.status.get("selected_handedness"),
                "fps": self.status.get("fps"),
                "pose_diagnostics": self.status.get("pose_diagnostics"),
                "target_positions": self.status.get("target_positions"),
                "landmarks": self.diagnostic_landmarks,
            }
            if self.diagnostic_log_path:
                directory = os.path.dirname(self.diagnostic_log_path)
                if directory:
                    os.makedirs(directory, exist_ok=True)
                with open(self.diagnostic_log_path, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record, ensure_ascii=True) + "\n")
            count = self.status.get("diagnostic_capture_count", 0) + 1
            message = "Captured {} pose".format(label.replace("_", " "))
            self.status["diagnostic_capture_count"] = count
            self.status["diagnostic_message"] = message
            return True, message


class WebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_bytes(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", PAGE.encode("utf-8"))
            return
        if self.path == "/status":
            _, status = self.server.state.snapshot()
            self._send_bytes(HTTPStatus.OK, "application/json", json.dumps(status).encode("utf-8"))
            return
        if self.path != "/video.mjpg":
            self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")
            return

        self.send_response(HTTPStatus.OK)
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.end_headers()
        try:
            while True:
                frame, _ = self.server.state.snapshot()
                if frame is None:
                    time.sleep(0.02)
                    continue
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n")
                self.wfile.write(f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii"))
                self.wfile.write(frame)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
                time.sleep(0.02)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_POST(self):  # noqa: N802
        calibration_actions = {
            "/calibration/open": "open",
            "/calibration/closed": "closed",
            "/calibration/reset": "reset",
        }
        diagnostic_actions = {
            "/diagnostics/occluded-index": "occluded_index",
            "/diagnostics/occluded-middle": "occluded_middle",
            "/diagnostics/occluded-ring": "occluded_ring",
            "/diagnostics/occluded-pinky": "occluded_pinky",
            "/diagnostics/closed-fist": "closed_fist",
            "/diagnostics/number-two": "number_two",
            "/diagnostics/open-hand": "open_hand",
        }
        content_length = int(self.headers.get("Content-Length", "0"))
        if content_length:
            self.rfile.read(content_length)
        action = calibration_actions.get(self.path)
        if action is not None:
            if not self.server.state.request_calibration(action):
                body = json.dumps({"ok": False, "error": "calibration mode is not active"}).encode("utf-8")
                self._send_bytes(HTTPStatus.CONFLICT, "application/json", body)
                return
            body = json.dumps({"ok": True, "action": action}).encode("utf-8")
            self._send_bytes(HTTPStatus.ACCEPTED, "application/json", body)
            return
        label = diagnostic_actions.get(self.path)
        if label is None:
            self._send_bytes(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")
            return
        success, message = self.server.state.capture_diagnostic(label)
        if not success:
            body = json.dumps({"ok": False, "error": message}).encode("utf-8")
            self._send_bytes(HTTPStatus.CONFLICT, "application/json", body)
            return
        body = json.dumps({"ok": True, "label": label, "message": message}).encode("utf-8")
        self._send_bytes(HTTPStatus.CREATED, "application/json", body)

    def log_message(self, format, *args):
        print(format % args, flush=True)


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ORCA Hand Vision</title>
<style>
body{margin:0;background:#111;color:#eee;font:16px system-ui,sans-serif}main{max-width:1280px;margin:auto}
img{display:block;width:100%;height:auto;background:#000}.status{margin:10px 12px;color:#bbb}
#calibration{display:none;padding:4px 12px 18px;border-top:1px solid #333}h1{font-size:20px;margin:12px 0 8px}
#diagnostics{display:none;padding:4px 12px 18px;border-top:1px solid #333}
#message{min-height:24px;margin:6px 0 12px}.controls{display:flex;flex-wrap:wrap;gap:10px}
button{min-height:44px;padding:0 18px;border:1px solid #555;border-radius:6px;background:#262626;color:#fff;font-size:16px;cursor:pointer}
button.primary{background:#176b3a;border-color:#258b50}button:disabled{cursor:not-allowed;opacity:.45}
.ready{color:#69db8d}.waiting{color:#ffd166}.meters{display:grid;grid-template-columns:repeat(5,minmax(90px,1fr));gap:8px;margin:8px 0 12px}
.meter{padding:8px;background:#1d1d1d;border:1px solid #333;border-radius:6px;text-align:center}.meter strong{display:block;font-size:22px}
@media(max-width:650px){.meters{grid-template-columns:repeat(2,minmax(110px,1fr))}}
</style></head>
<body><main>
<img src="/video.mjpg" alt="ORCA hand camera stream">
<p class="status" id="status">connecting...</p>
<section id="calibration">
<h1>视觉姿态标定</h1>
<div id="message">等待服务状态...</div>
<div class="controls">
<button class="primary" id="open" onclick="capturePose('open')">采集张开手</button>
<button class="primary" id="closed" onclick="capturePose('closed')">采集握拳</button>
<button id="reset" onclick="capturePose('reset')">重置本次采集</button>
</div>
</section>
<section id="diagnostics">
<h1>关节目标诊断</h1>
<div class="meters" id="meters"></div>
<div id="diagnostic-message">将对应手指完全蜷缩并保持稳定，然后点击相应按钮。</div>
<div class="controls">
<button class="primary" onclick="captureDiagnostic('number-two')">记录数字 2</button>
<button class="primary" onclick="captureDiagnostic('open-hand')">记录完全张开</button>
<button class="primary" onclick="captureDiagnostic('occluded-index')">记录食指遮挡</button>
<button class="primary" onclick="captureDiagnostic('occluded-middle')">记录中指遮挡</button>
<button class="primary" onclick="captureDiagnostic('occluded-ring')">记录无名指遮挡</button>
<button class="primary" onclick="captureDiagnostic('occluded-pinky')">记录小指遮挡</button>
<button class="primary" onclick="captureDiagnostic('closed-fist')">记录完整握拳</button>
</div>
</section>
</main>
<script>
let requestPending=false;
async function capturePose(action){
  requestPending=true; updateButtons(window.lastStatus);
  try{const response=await fetch('/calibration/'+action,{method:'POST'});if(!response.ok)throw new Error(await response.text());}
  catch(error){document.getElementById('message').textContent='请求失败：'+error.message;}
  finally{requestPending=false;setTimeout(refreshStatus,150);}
}
async function captureDiagnostic(label){
  const message=document.getElementById('diagnostic-message');message.textContent='正在记录...';
  try{const response=await fetch('/diagnostics/'+label,{method:'POST'});const result=await response.json();if(!response.ok)throw new Error(result.error||'capture failed');message.textContent='记录成功，编号 '+(window.lastStatus.diagnostic_capture_count+1);}
  catch(error){message.textContent='记录失败：'+error.message;}
  finally{setTimeout(refreshStatus,150);}
}
function flexPercent(value){return Math.round(100*Math.max(0,Math.min(1,value||0)));}
function updateMeters(status){
  const diagnostics=status.pose_diagnostics;if(!diagnostics)return;
  const values=[];
  for(const name of ['index','middle','ring','pinky']){const finger=diagnostics.fingers[name];values.push([name,'MCP '+flexPercent(finger.mcp_fraction)+'% / PIP '+flexPercent(finger.pip_fraction)+'%']);}
  const thumb=diagnostics.thumb;values.push(['thumb','MCP '+flexPercent(thumb.mcp_fraction)+'% / IP '+flexPercent(thumb.ip_fraction)+'% / ABD '+flexPercent(thumb.abd_fraction)+'%']);
  document.getElementById('meters').innerHTML=values.map(item=>'<div class="meter">'+item[0]+'<strong>'+item[1]+'</strong></div>').join('');
}
function updateButtons(status){
  if(!status)return;
  const collecting=Boolean(status.calibration_stage);
  document.getElementById('open').disabled=requestPending||collecting;
  document.getElementById('closed').disabled=requestPending||collecting;
  document.getElementById('reset').disabled=requestPending;
}
async function refreshStatus(){
  try{
    const status=await fetch('/status',{cache:'no-store'}).then(response=>response.json());window.lastStatus=status;
    document.getElementById('status').textContent='fps '+status.fps.toFixed(1)+' | hands '+status.hands+' | detected '+(status.handedness||'-')+' | control '+(status.selected_handedness||'-')+' | torque '+status.torque_enabled;
    document.getElementById('calibration').style.display=status.calibration_mode?'block':'none';
    document.getElementById('diagnostics').style.display=status.calibration_mode?'none':'block';
    updateMeters(status);
    if(status.diagnostic_message)document.getElementById('diagnostic-message').textContent=status.diagnostic_message+'，共 '+status.diagnostic_capture_count+' 条';
    if(status.calibration_mode){
      const open=status.calibration_open_ready?'张开手：已采集':'张开手：未采集';
      const closed=status.calibration_closed_ready?'握拳：已采集':'握拳：未采集';
      const progress=status.calibration_stage?' ('+status.calibration_samples+'/'+status.calibration_target+')':'';
      const message=(status.calibration_message||'请选择要采集的姿态')+progress+' | '+open+' | '+closed;
      const messageNode=document.getElementById('message');messageNode.textContent=message;
      messageNode.className=status.calibration_open_ready&&status.calibration_closed_ready?'ready':'waiting';
      updateButtons(status);
    }
  }catch(error){document.getElementById('status').textContent='connection lost';}
}
refreshStatus();setInterval(refreshStatus,500);
</script>
</body></html>"""

HAND_EDGES = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
)
PHYSICAL_HANDEDNESS = {"Left": "Right", "Right": "Left"}


def draw_hand_landmarks(frame, landmarks):
    height, width = frame.shape[:2]
    pixels = [(int(point.x * width), int(point.y * height)) for point in landmarks]
    for start, end in HAND_EDGES:
        cv2.line(frame, pixels[start], pixels[end], (80, 220, 80), 2)
    for x, y in pixels:
        cv2.circle(frame, (x, y), 4, (30, 240, 240), -1)


def serialize_landmarks(landmarks):
    if landmarks is None:
        return None
    def optional_float(point, name):
        value = getattr(point, name, None)
        return 0.0 if value is None else float(value)

    return [
        {
            "x": round(float(point.x), 6),
            "y": round(float(point.y), 6),
            "z": round(float(point.z), 6),
            "visibility": round(optional_float(point, "visibility"), 6),
            "presence": round(optional_float(point, "presence"), 6),
        }
        for point in landmarks
    ]


def clamp_step(previous, target, maximum):
    delta = max(-maximum, min(maximum, target - previous))
    return previous + delta


def select_hand(result, desired_handedness):
    detected_hands = result.hand_landmarks or []
    world_hands = result.hand_world_landmarks or []
    selected = None
    selected_world = None
    selected_label = None
    physical_labels = []
    for index, candidate in enumerate(detected_hands):
        raw_label = None
        if result.handedness and index < len(result.handedness):
            raw_label = result.handedness[index][0].category_name
        physical_label = PHYSICAL_HANDEDNESS.get(raw_label, raw_label)
        physical_labels.append(physical_label)
        if desired_handedness == "Any" or physical_label == desired_handedness:
            selected = candidate
            if index < len(world_hands):
                selected_world = world_hands[index]
            selected_label = physical_label
            break
    return detected_hands, world_hands, selected, selected_world, selected_label, physical_labels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", default="/dev/video0")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument(
        "--pixel-format",
        choices=("MJPG", "YUYV"),
        default="MJPG",
        help="Camera pixel format; MJPG allows higher USB camera frame rates.",
    )
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument(
        "--config",
        default=os.path.join(
            PROJECT_ROOT, "orca_core", "models", "v1", "orcahand-left", "config.yaml"
        ),
    )
    parser.add_argument(
        "--model", default=os.path.join(PROJECT_ROOT, "hand_landmarker.task")
    )
    parser.add_argument("--enable-hand", action="store_true", help="Connect to the physical ORCA hand.")
    parser.add_argument(
        "--calibrate-vision",
        action="store_true",
        help="Collect personal open-hand and fist vision calibration without connecting to ORCA.",
    )
    parser.add_argument(
        "--vision-calibration",
        default=os.path.join(PROJECT_ROOT, "vision_calibration.yaml"),
        help="Path to the personal vision calibration file.",
    )
    parser.add_argument(
        "--diagnostic-log",
        default=os.path.join(PROJECT_ROOT, "vision_diagnostics.jsonl"),
        help="Path used by the web pose diagnostic capture buttons.",
    )
    parser.add_argument(
        "--thumb-closed-pose",
        default=os.path.join(PROJECT_ROOT, "thumb_closed_pose.yaml"),
        help="Optional recorded ORCA thumb pose used when the observed thumb is closed.",
    )
    parser.add_argument("--handedness", choices=("Any", "Left", "Right"), default="Left")
    parser.add_argument("--include-abduction", action="store_true")
    parser.add_argument("--send-hz", type=float, default=15.0)
    parser.add_argument("--smoothing", type=float, default=0.25)
    parser.add_argument("--max-step-deg", type=float, default=2.0)
    args = parser.parse_args()
    if args.enable_hand and args.handedness != "Left":
        parser.error("--enable-hand requires --handedness Left")
    if args.enable_hand and args.calibrate_vision:
        parser.error("--calibrate-vision cannot be combined with --enable-hand")

    capture = cv2.VideoCapture(args.camera, cv2.CAP_V4L2)
    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*args.pixel_format))
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    capture.set(cv2.CAP_PROP_FPS, args.fps)
    capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not capture.isOpened():
        raise RuntimeError("Unable to open camera {}".format(args.camera))
    actual_width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    actual_height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    actual_fps = capture.get(cv2.CAP_PROP_FPS)
    actual_fourcc = int(capture.get(cv2.CAP_PROP_FOURCC))
    actual_pixel_format = "".join(
        chr((actual_fourcc >> (8 * index)) & 0xFF) for index in range(4)
    )
    print(
        "Camera: {}x{} @ {:.1f} FPS, format {}".format(
            actual_width, actual_height, actual_fps, actual_pixel_format
        ),
        flush=True,
    )

    state = SharedState(args.diagnostic_log)
    server = ThreadingHTTPServer((args.host, args.port), WebHandler)
    server.state = state
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    stop_event = threading.Event()

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    hand = None
    torque_enabled = False
    previous_targets = {}
    last_hand_seen = time.monotonic()
    if args.enable_hand:
        from orca_core import OrcaHand
        from orca_core.hardware.feetech_client import FeetechClient
        from orca_core.utils.utils import auto_detect_port, find_single_usb_serial_port

        hand = OrcaHand(config_path=args.config)
        expected_ids = list(hand.config.motor_ids)
        scan_port = hand.config.port
        if scan_port == "auto":
            scan_port = auto_detect_port("feetech") or find_single_usb_serial_port()
        if not scan_port:
            raise RuntimeError("No USB serial adapter found")
        found = FeetechClient.scan_for_motors(
            scan_port, (min(expected_ids), max(expected_ids)), [hand.config.baudrate]
        )
        found_ids = sorted(item["id"] for item in found)
        missing_ids = sorted(set(expected_ids) - set(found_ids))
        if missing_ids:
            raise RuntimeError(
                "ORCA motor preflight failed: missing IDs {} (detected {})".format(
                    missing_ids, found_ids
                )
            )
        success, message = hand.connect(interactive=False)
        if not success:
            raise RuntimeError(message)
        try:
            current_positions = hand.get_joint_position().as_dict()
        except Exception as error:
            hand.disconnect()
            raise RuntimeError("Unable to read the initial ORCA position: {}".format(error)) from error
        previous_targets = {joint: float(value) for joint, value in current_positions.items()}
        state.update(None, hand_enabled=True, last_error=None)

    options = vision.HandLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=args.model),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=1,
        min_hand_detection_confidence=0.65,
        min_hand_presence_confidence=0.65,
        min_tracking_confidence=0.65,
    )
    landmarker = vision.HandLandmarker.create_from_options(options)
    if args.calibrate_vision:
        print("Vision calibration stream: http://{}:{}/".format(args.host, args.port), flush=True)
        sample_target = 45
        calibration_samples = {"open": [], "closed": []}
        active_stage = None
        calibration_message = "Select a pose to capture"
        previous_frame_time = time.monotonic()
        timestamp_ms = 0
        state.update_status(
            calibration_mode=True,
            calibration_stage=None,
            calibration_samples=0,
            calibration_target=sample_target,
            calibration_open_ready=False,
            calibration_closed_ready=False,
            calibration_message=calibration_message,
            last_error=None,
        )
        try:
            while not stop_event.is_set():
                ok, frame = capture.read()
                if not ok:
                    time.sleep(0.03)
                    continue
                frame = cv2.flip(frame, 1)
                timestamp_ms = max(timestamp_ms + 1, int(time.monotonic() * 1000))
                rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                result = landmarker.detect_for_video(
                    mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame), timestamp_ms
                )
                detected_hands, _world_hands, selected, selected_world, selected_label, physical_labels = select_hand(
                    result, args.handedness
                )
                for index, candidate in enumerate(detected_hands):
                    draw_hand_landmarks(frame, candidate)
                    if index < len(physical_labels) and physical_labels[index]:
                        point = candidate[0]
                        cv2.putText(
                            frame,
                            "physical {}".format(physical_labels[index]),
                            (int(point.x * frame.shape[1]), int(point.y * frame.shape[0]) - 12),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.55,
                            (30, 240, 240),
                            2,
                        )

                action = state.take_calibration_request()
                if action == "reset":
                    calibration_samples = {"open": [], "closed": []}
                    active_stage = None
                    calibration_message = "Capture reset; select a pose"
                    state.update_status(last_error=None)
                elif action in calibration_samples:
                    calibration_samples[action] = []
                    active_stage = action
                    calibration_message = "Hold the requested pose steady and keep the full left hand visible"
                    state.update_status(last_error=None)

                if active_stage is not None and selected is not None:
                    calibration_samples[active_stage].append(
                        landmarks_to_measurements(selected_world or selected)
                    )
                    if len(calibration_samples[active_stage]) >= sample_target:
                        completed_stage = active_stage
                        active_stage = None
                        calibration_message = "{} pose captured".format(completed_stage.capitalize())
                        print(
                            "Captured {} valid {} samples.".format(
                                len(calibration_samples[completed_stage]), completed_stage
                            ),
                            flush=True,
                        )
                        if all(len(calibration_samples[stage]) >= sample_target for stage in ("open", "closed")):
                            try:
                                calibration = fit_vision_calibration(
                                    calibration_samples["open"], calibration_samples["closed"]
                                )
                                save_vision_calibration(args.vision_calibration, calibration)
                                calibration_message = "Calibration saved successfully"
                                state.update_status(last_error=None)
                                print(
                                    "Saved vision calibration to {}".format(args.vision_calibration),
                                    flush=True,
                                )
                            except Exception as error:
                                calibration_message = "Calibration fit failed; recapture either pose"
                                state.update_status(last_error=str(error))
                                print("Vision calibration fit failed: {}".format(error), flush=True)

                now = time.monotonic()
                frame_fps = 1.0 / max(1e-6, now - previous_frame_time)
                previous_frame_time = now
                current_samples = len(calibration_samples[active_stage]) if active_stage else 0
                overlay = (
                    "VISION CALIBRATION {} {}/{}".format(
                        active_stage.upper(), current_samples, sample_target
                    )
                    if active_stage
                    else "VISION CALIBRATION READY"
                )
                cv2.putText(
                    frame,
                    overlay,
                    (16, 32),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.72,
                    (30, 240, 30),
                    2,
                )
                ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                if ok:
                    state.update(
                        encoded.tobytes(),
                        hands=len(detected_hands),
                        handedness=physical_labels[0] if physical_labels else None,
                        selected_handedness=selected_label,
                        fps=frame_fps,
                        calibration_mode=True,
                        calibration_stage=active_stage,
                        calibration_samples=current_samples,
                        calibration_target=sample_target,
                        calibration_open_ready=len(calibration_samples["open"]) >= sample_target,
                        calibration_closed_ready=len(calibration_samples["closed"]) >= sample_target,
                        calibration_message=calibration_message,
                    )
        finally:
            stop_event.set()
            capture.release()
            landmarker.close()
            state.update(None, running=False, calibration_mode=True)
            server.shutdown()
            server.server_close()
        return 0

    vision_calibration = load_vision_calibration(args.vision_calibration)
    thumb_closed_pose = load_thumb_closed_pose(args.thumb_closed_pose)
    print("Vision calibration: {}".format(args.vision_calibration), flush=True)
    print(
        "Custom thumb closed pose: {}".format(
            args.thumb_closed_pose if thumb_closed_pose else "not recorded"
        ),
        flush=True,
    )
    smoother = ExponentialSmoother(args.smoothing)
    last_command = 0.0
    previous_time = time.monotonic()
    timestamp_ms = 0
    print("ORCA Pi web stream: http://{}:{}/".format(args.host, args.port), flush=True)
    try:
        while not stop_event.is_set():
            ok, frame = capture.read()
            if not ok:
                time.sleep(0.03)
                continue
            frame = cv2.flip(frame, 1)
            timestamp_ms = max(timestamp_ms + 1, int(time.monotonic() * 1000))
            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            result = landmarker.detect_for_video(
                mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame), timestamp_ms
            )
            detected_hands, _world_hands, selected, selected_world, selected_label, physical_labels = select_hand(
                result, args.handedness
            )
            detected_label = physical_labels[0] if physical_labels else None

            if detected_hands:
                for index, candidate in enumerate(detected_hands):
                    draw_hand_landmarks(frame, candidate)
                    if index < len(physical_labels) and physical_labels[index]:
                        point = candidate[0]
                        cv2.putText(
                            frame,
                            "physical {}".format(physical_labels[index]),
                            (int(point.x * frame.shape[1]), int(point.y * frame.shape[0]) - 12),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.55,
                            (30, 240, 240),
                            2,
                        )

            now = time.monotonic()
            frame_fps = 1.0 / max(1e-6, now - previous_time)
            previous_time = now
            mapped_targets = None
            pose_diagnostics = None
            if selected is not None:
                last_hand_seen = now
                pose_diagnostics = {}
                control_landmarks = selected_world or selected
                mapped_targets = smoother.update(landmarks_to_joint_targets(
                    control_landmarks,
                    include_abduction=args.include_abduction,
                    diagnostics=pose_diagnostics,
                    vision_calibration=vision_calibration,
                    thumb_closed_pose=thumb_closed_pose,
                ))
            if (
                mapped_targets is not None
                and hand is not None
                and now - last_command >= 1.0 / max(1.0, args.send_hz)
            ):
                if not torque_enabled:
                    current_positions = hand.get_joint_position().as_dict()
                    previous_targets = {
                        joint: float(value) for joint, value in current_positions.items()
                    }
                    hand.init_joints(move_to_neutral=False)
                    torque_enabled = True
                limited = {
                    joint: clamp_step(previous_targets.get(joint, value), value, args.max_step_deg)
                    for joint, value in mapped_targets.items()
                }
                hand.set_joint_positions(limited, num_steps=1)
                previous_targets = limited
                last_command = now

            if hand is not None and torque_enabled and now - last_hand_seen > 0.5:
                hand.disable_torque()
                torque_enabled = False

            cv2.putText(frame, "ORCA Pi  hands={}  fps={:.1f}  torque={}".format(
                len(detected_hands), frame_fps, torque_enabled
            ), (16, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (30, 240, 30), 2)
            ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                state.update(
                    encoded.tobytes(), hands=len(detected_hands), handedness=detected_label,
                    selected_handedness=selected_label,
                    fps=frame_fps, torque_enabled=torque_enabled,
                    target_positions=mapped_targets,
                    pose_diagnostics=pose_diagnostics,
                    diagnostic_landmarks={
                        "image": serialize_landmarks(selected),
                        "world": serialize_landmarks(selected_world),
                    } if selected is not None else None,
                )
    finally:
        stop_event.set()
        capture.release()
        landmarker.close()
        state.update(None, running=False)
        server.shutdown()
        server.server_close()
        if hand is not None:
            try:
                hand.disable_torque()
            finally:
                hand.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
