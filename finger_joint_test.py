"""Safely identify the ORCA index, middle, ring, and pinky motor mappings."""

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

from orca_core import OrcaHand
from orca_core.hardware.feetech_client import FeetechClient


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


FINGERS = ("index", "middle", "ring", "pinky")
JOINT_TYPES = ("abd", "mcp", "pip")
TEST_JOINTS = tuple(
    "{}_{}".format(finger, joint_type)
    for finger in FINGERS
    for joint_type in JOINT_TYPES
)
JOINT_DESCRIPTIONS = {
    "abd": "掌侧根部左右摆动轴",
    "mcp": "靠近掌心的屈伸轴",
    "pip": "更靠近指尖的屈伸轴",
}


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class FingerTestState:
    def __init__(self, hand, step_degrees, hold_seconds, max_current):
        self.hand = hand
        self.step_degrees = float(step_degrees)
        self.hold_seconds = float(hold_seconds)
        self.max_current = int(max_current)
        self.lock = threading.Lock()
        self.operation_lock = threading.Lock()
        self.abort_event = threading.Event()
        self.busy = False
        self.torque_enabled = False
        self.last_action = "已连接，所有舵机均未上力"
        self.last_error = None
        self.positions = self._read_positions()
        self.joints = {
            joint: {
                "motor_id": int(hand.config.joint_to_motor_map[joint]),
                "inverted": bool(hand.config.joint_inversion_dict.get(joint, False)),
                "description": JOINT_DESCRIPTIONS[joint.rsplit("_", 1)[1]],
                "rom": [float(value) for value in hand.config.joint_roms_dict[joint]],
            }
            for joint in TEST_JOINTS
        }

    def _read_positions(self):
        positions = self.hand.get_joint_position().as_dict()
        return {joint: round(float(positions[joint]), 3) for joint in TEST_JOINTS}

    def snapshot(self):
        with self.lock:
            return {
                "connected": True,
                "busy": self.busy,
                "torque_enabled": self.torque_enabled,
                "step_degrees": self.step_degrees,
                "hold_seconds": self.hold_seconds,
                "max_current": self.max_current,
                "positions": dict(self.positions),
                "joints": self.joints,
                "last_action": self.last_action,
                "last_error": self.last_error,
            }

    def _set_status(self, **values):
        with self.lock:
            for key, value in values.items():
                setattr(self, key, value)

    def emergency_stop(self):
        self.abort_event.set()
        failed_ids = self.hand.disable_torque()
        message = "全部舵机已卸力"
        error = None
        if failed_ids:
            error = "以下舵机未确认卸力: {}".format(failed_ids)
        self._set_status(
            torque_enabled=False,
            last_action=message,
            last_error=error,
        )
        return not failed_ids, error or message

    def _move_partial(self, joint, start, target):
        distance = abs(target - start)
        steps = max(1, int(round(distance)))
        for index in range(1, steps + 1):
            if self.abort_event.is_set():
                return False
            value = start + (target - start) * index / steps
            self.hand.set_joint_positions({joint: value}, num_steps=1)
            time.sleep(0.08)
        return True

    def pulse(self, joint, direction):
        if joint not in TEST_JOINTS or direction not in (-1, 1):
            return False, "无效的关节或方向"
        with self.lock:
            if self.busy:
                return False, "另一个点动仍在执行"
            self.abort_event.clear()
            self.busy = True
            self.last_error = None
            self.last_action = "准备测试 {}".format(joint)

        with self.operation_lock:
            motor_id = self.joints[joint]["motor_id"]
            try:
                self.hand.disable_torque()
                if self.abort_event.is_set():
                    return False, "点动已中止"
                self.hand.set_control_mode(self.hand.config.control_mode, [motor_id])
                self.hand.set_max_current(self.max_current)
                current_positions = self.hand.get_joint_position().as_dict()
                start = float(current_positions[joint])
                lower, upper = self.hand.config.joint_roms_dict[joint]
                requested = start + direction * self.step_degrees
                target = max(float(lower), min(float(upper), requested))
                if abs(target - start) < 0.5:
                    raise RuntimeError("当前关节已接近该方向的行程边界")

                self.hand.set_joint_positions({joint: start}, num_steps=1)
                if self.abort_event.is_set():
                    return False, "点动已中止"
                failed_ids = self.hand.enable_torque([motor_id])
                if failed_ids:
                    raise RuntimeError("舵机 {} 未确认上力".format(motor_id))
                self._set_status(torque_enabled=True)

                if not self._move_partial(joint, start, target):
                    return False, "点动已中止"
                deadline = time.monotonic() + self.hold_seconds
                while time.monotonic() < deadline:
                    if self.abort_event.wait(0.05):
                        return False, "点动已中止"
                if not self._move_partial(joint, target, start):
                    return False, "回程已中止"

                direction_name = "正向" if direction > 0 else "负向"
                message = "{} {} 点动完成，电机 {} 已卸力".format(
                    joint, direction_name, motor_id
                )
                self._set_status(last_action=message)
                return True, message
            except Exception as error:
                message = str(error)
                self._set_status(last_error=message, last_action="点动失败")
                return False, message
            finally:
                self.hand.disable_torque([motor_id])
                try:
                    positions = self._read_positions()
                except Exception:
                    positions = self.positions
                self._set_status(
                    busy=False,
                    torque_enabled=False,
                    positions=positions,
                )


class WebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path in ("/", "/index.html"):
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", PAGE.encode("utf-8"))
            return
        if self.path == "/status":
            body = json.dumps(self.server.state.snapshot(), ensure_ascii=False).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", body)
            return
        self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length) if length else b"{}"
        if self.path == "/stop":
            success, message = self.server.state.emergency_stop()
        elif self.path == "/pulse":
            try:
                request = json.loads(raw_body.decode("utf-8"))
                success, message = self.server.state.pulse(
                    request.get("joint"), int(request.get("direction", 0))
                )
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                success, message = False, str(error)
        else:
            self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")
            return
        status = HTTPStatus.OK if success else HTTPStatus.CONFLICT
        body = json.dumps({"ok": success, "message": message}, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def log_message(self, format, *args):
        print(format % args, flush=True)


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ORCA 四指关节映射检查</title>
<style>
body{margin:0;background:#111;color:#eee;font:16px system-ui,sans-serif}main{max-width:1180px;margin:auto;padding:16px}
h1{font-size:24px;margin:0 0 8px}.warning{padding:12px;border-left:4px solid #f0a020;background:#231d13;color:#ffd98a;line-height:1.5}
#status{padding:10px 0;color:#9fdfb0;min-height:24px}.error{color:#ff8b8b}.finger{padding:10px 0 16px;border-top:1px solid #333}.finger h2{font-size:19px;margin:0 0 8px}
.grid{display:grid;grid-template-columns:repeat(3,minmax(250px,1fr));gap:10px}.joint{border:1px solid #333;background:#1b1b1b;border-radius:6px;padding:12px}
.joint h3{font-size:17px;margin:0 0 5px}.meta{color:#aaa;font-size:14px;line-height:1.5;min-height:62px}.controls{display:flex;gap:8px;margin-top:10px}
button{min-height:44px;padding:0 15px;border:1px solid #555;border-radius:6px;background:#2b2b2b;color:white;font-size:15px;cursor:pointer;flex:1}
button.positive{background:#176b3a;border-color:#258b50}button.stop{width:100%;background:#8d2020;border-color:#c43838;font-weight:700}
button:disabled{opacity:.45;cursor:not-allowed}@media(max-width:850px){.grid{grid-template-columns:1fr}}
</style></head><body><main>
<h1>ORCA 四指关节映射检查</h1>
<div class="warning">每次只给一个电机上力，以 5° 往返后自动卸力。先点 +5° 并观察实际运动的手指、关节位置和方向；出现异常立即点击“全部卸力”。</div>
<div id="status">正在连接...</div>
<section class="finger"><h2>食指 index</h2><div class="grid">
<article class="joint"><h3>index_abd</h3><div class="meta">掌侧根部左右摆动轴<br><span id="index_abd-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('index_abd',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('index_abd',1)">+ 5°</button></div></article>
<article class="joint"><h3>index_mcp</h3><div class="meta">靠近掌心的屈伸轴<br><span id="index_mcp-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('index_mcp',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('index_mcp',1)">+ 5°</button></div></article>
<article class="joint"><h3>index_pip</h3><div class="meta">更靠近指尖的屈伸轴<br><span id="index_pip-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('index_pip',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('index_pip',1)">+ 5°</button></div></article>
</div></section>
<section class="finger"><h2>中指 middle</h2><div class="grid">
<article class="joint"><h3>middle_abd</h3><div class="meta">掌侧根部左右摆动轴<br><span id="middle_abd-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('middle_abd',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('middle_abd',1)">+ 5°</button></div></article>
<article class="joint"><h3>middle_mcp</h3><div class="meta">靠近掌心的屈伸轴<br><span id="middle_mcp-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('middle_mcp',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('middle_mcp',1)">+ 5°</button></div></article>
<article class="joint"><h3>middle_pip</h3><div class="meta">更靠近指尖的屈伸轴<br><span id="middle_pip-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('middle_pip',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('middle_pip',1)">+ 5°</button></div></article>
</div></section>
<section class="finger"><h2>无名指 ring</h2><div class="grid">
<article class="joint"><h3>ring_abd</h3><div class="meta">掌侧根部左右摆动轴<br><span id="ring_abd-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('ring_abd',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('ring_abd',1)">+ 5°</button></div></article>
<article class="joint"><h3>ring_mcp</h3><div class="meta">靠近掌心的屈伸轴<br><span id="ring_mcp-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('ring_mcp',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('ring_mcp',1)">+ 5°</button></div></article>
<article class="joint"><h3>ring_pip</h3><div class="meta">更靠近指尖的屈伸轴<br><span id="ring_pip-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('ring_pip',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('ring_pip',1)">+ 5°</button></div></article>
</div></section>
<section class="finger"><h2>小指 pinky</h2><div class="grid">
<article class="joint"><h3>pinky_abd</h3><div class="meta">掌侧根部左右摆动轴<br><span id="pinky_abd-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('pinky_abd',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('pinky_abd',1)">+ 5°</button></div></article>
<article class="joint"><h3>pinky_mcp</h3><div class="meta">靠近掌心的屈伸轴<br><span id="pinky_mcp-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('pinky_mcp',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('pinky_mcp',1)">+ 5°</button></div></article>
<article class="joint"><h3>pinky_pip</h3><div class="meta">更靠近指尖的屈伸轴<br><span id="pinky_pip-info">正在读取...</span></div><div class="controls"><button class="pulse-control" onclick="pulse('pinky_pip',-1)">- 5°</button><button class="positive pulse-control" onclick="pulse('pinky_pip',1)">+ 5°</button></div></article>
</div></section>
<button class="stop" onclick="stopAll()">全部卸力</button>
</main><script>
const jointNames=['index_abd','index_mcp','index_pip','middle_abd','middle_mcp','middle_pip','ring_abd','ring_mcp','ring_pip','pinky_abd','pinky_mcp','pinky_pip'];
async function post(path,data){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{})});const result=await response.json();if(!response.ok)throw new Error(result.message);return result;}
async function pulse(joint,direction){try{await post('/pulse',{joint:joint,direction:direction});}catch(error){document.getElementById('status').textContent='失败：'+error.message;}finally{refresh();}}
async function stopAll(){try{await post('/stop',{});}catch(error){}finally{refresh();}}
function render(state){const status=document.getElementById('status');status.textContent=(state.busy?'点动执行中 | ':'')+(state.last_error?'错误：'+state.last_error:state.last_action)+' | 扭矩 '+(state.torque_enabled?'开启':'关闭');status.className=state.last_error?'error':'';
jointNames.forEach(function(joint){const info=state.joints[joint];const position=Number(state.positions[joint]);document.getElementById(joint+'-info').textContent='电机 ID '+info.motor_id+' | 反向映射 '+(info.inverted?'是':'否')+' | 当前 '+position.toFixed(1)+'°';});
document.querySelectorAll('.pulse-control').forEach(function(button){button.disabled=state.busy;});}
async function refresh(){try{render(await fetch('/status',{cache:'no-store'}).then(function(response){return response.json();}));}catch(error){document.getElementById('status').textContent='连接断开';}}
refresh();setInterval(refresh,500);
</script></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument(
        "--config",
        default=os.path.join(
            PROJECT_ROOT, "orca_core", "models", "v1", "orcahand-left", "config.yaml"
        ),
    )
    parser.add_argument("--step-deg", type=float, default=5.0)
    parser.add_argument("--hold-seconds", type=float, default=1.2)
    parser.add_argument("--max-current", type=int, default=150)
    args = parser.parse_args()

    hand = OrcaHand(config_path=args.config)
    expected_ids = list(hand.config.motor_ids)
    found = FeetechClient.scan_for_motors(
        hand.config.port,
        (min(expected_ids), max(expected_ids)),
        [hand.config.baudrate],
    )
    found_ids = sorted(item["id"] for item in found)
    missing_ids = sorted(set(expected_ids) - set(found_ids))
    if missing_ids:
        raise RuntimeError("Missing motor IDs: {} (detected {})".format(missing_ids, found_ids))
    success, message = hand.connect(interactive=False)
    if not success:
        raise RuntimeError(message)
    if not hand.calibrated:
        hand.disconnect()
        raise RuntimeError("ORCA hand is not calibrated")

    hand.disable_torque()
    state = FingerTestState(hand, args.step_deg, args.hold_seconds, args.max_current)
    server = ThreadingHTTPServer((args.host, args.port), WebHandler)
    server.state = state
    stop_event = threading.Event()

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    print("Four-finger joint test: http://{}:{}/".format(args.host, args.port), flush=True)
    try:
        while not stop_event.wait(0.5):
            pass
    finally:
        state.emergency_stop()
        server.shutdown()
        server.server_close()
        hand.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
