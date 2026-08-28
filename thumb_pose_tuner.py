"""Tune and record a reproducible powered ORCA thumb closed pose."""

from __future__ import annotations

import argparse
import os
import json
import os
import signal
import threading
import time
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

import yaml

from orca_core import OrcaHand
from orca_core.hardware.feetech_client import FeetechClient


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


THUMB_JOINTS = ("thumb_mcp", "thumb_abd", "thumb_pip", "thumb_dip")
JOINT_LABELS = {
    "thumb_mcp": "MCP 第二靠近指尖的关节",
    "thumb_abd": "ABD 第二靠近掌心，靠近 / 远离其他手指",
    "thumb_pip": "PIP 最靠近指尖的关节",
    "thumb_dip": "DIP 最靠近掌心的关节",
}


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class TuningState:
    def __init__(self, hand, output_path, step_degrees, max_current):
        self.hand = hand
        self.output_path = Path(output_path)
        self.step_degrees = float(step_degrees)
        self.max_current = int(max_current)
        self.thumb_motor_ids = [
            int(hand.config.joint_to_motor_map[joint]) for joint in THUMB_JOINTS
        ]
        self.lock = threading.Lock()
        self.hardware_lock = threading.Lock()
        self.busy = False
        self.torque_enabled = False
        self.actual_positions = self._read_positions()
        self.target_positions = dict(self.actual_positions)
        self.saved_positions = self._load_saved_positions()
        self.last_action = "全部舵机已卸力；点击“开始调姿”后使用关节按钮调整"
        self.last_error = None

    def _read_positions(self):
        raw = self.hand.get_joint_position().as_dict()
        positions = {}
        for joint in THUMB_JOINTS:
            value = raw.get(joint)
            if value is None:
                raise RuntimeError("无法读取 {} 位置".format(joint))
            positions[joint] = round(float(value), 3)
        return positions

    def _load_saved_positions(self):
        if not self.output_path.exists():
            return None
        with self.output_path.open("r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream) or {}
        raw = data.get("joints", {})
        if not all(joint in raw for joint in THUMB_JOINTS):
            return None
        return {joint: round(float(raw[joint]), 3) for joint in THUMB_JOINTS}

    def _set_status(self, **values):
        with self.lock:
            for key, value in values.items():
                setattr(self, key, value)

    def snapshot(self):
        with self.lock:
            return {
                "connected": True,
                "busy": self.busy,
                "torque_enabled": self.torque_enabled,
                "step_degrees": self.step_degrees,
                "max_current": self.max_current,
                "actual_positions": dict(self.actual_positions),
                "target_positions": dict(self.target_positions),
                "saved_positions": (
                    dict(self.saved_positions) if self.saved_positions else None
                ),
                "joint_labels": dict(JOINT_LABELS),
                "last_action": self.last_action,
                "last_error": self.last_error,
            }

    def _clamp(self, joint, value):
        lower, upper = self.hand.config.joint_roms_dict[joint]
        return max(float(lower), min(float(upper), float(value)))

    def _move_joint(self, joint, start, target):
        distance = abs(target - start)
        steps = max(1, int(round(distance)))
        for index in range(1, steps + 1):
            value = start + (target - start) * index / steps
            self.hand.set_joint_positions({joint: value}, num_steps=1)
            time.sleep(0.06)

    def enable_adjustment(self):
        with self.lock:
            if self.busy:
                return False, "另一个操作仍在执行"
            if self.torque_enabled:
                return True, "拇指调姿已经启用"
            self.busy = True
            self.last_action = "正在低电流锁定当前舵机位置"
            self.last_error = None

        with self.hardware_lock:
            try:
                failed_ids = self.hand.disable_torque()
                if failed_ids:
                    raise RuntimeError("以下舵机未确认卸力: {}".format(failed_ids))
                actual = self._read_positions()
                targets = {
                    joint: self._clamp(joint, actual[joint])
                    for joint in THUMB_JOINTS
                }
                self.hand.set_control_mode(
                    self.hand.config.control_mode, self.thumb_motor_ids
                )
                self.hand.set_max_current(self.max_current)
                self.hand.set_joint_positions(targets, num_steps=1)
                failed_ids = self.hand.enable_torque(self.thumb_motor_ids)
                if failed_ids:
                    self.hand.disable_torque()
                    raise RuntimeError(
                        "以下拇指舵机未确认上力: {}".format(failed_ids)
                    )
                self._set_status(
                    actual_positions=actual,
                    target_positions=targets,
                    torque_enabled=True,
                    last_action="拇指已低电流锁定；使用 − / + 按钮调整",
                    last_error=None,
                )
                return True, "调姿已启用"
            except Exception as error:
                self.hand.disable_torque()
                self._set_status(
                    torque_enabled=False,
                    last_action="调姿启动失败，舵机已卸力",
                    last_error=str(error),
                )
                return False, str(error)
            finally:
                self._set_status(busy=False)

    def adjust(self, joint, direction):
        if joint not in THUMB_JOINTS or direction not in (-1, 1):
            return False, "无效的关节或方向"
        with self.lock:
            if self.busy:
                return False, "另一个操作仍在执行"
            if not self.torque_enabled:
                return False, "请先点击“开始调姿”"
            self.busy = True
            self.last_action = "正在调整 {}".format(joint)
            self.last_error = None
            start = float(self.target_positions[joint])

        with self.hardware_lock:
            try:
                target = self._clamp(
                    joint, start + direction * self.step_degrees
                )
                if abs(target - start) < 0.1:
                    raise RuntimeError("{} 已接近该方向安全边界".format(joint))
                self._move_joint(joint, start, target)
                actual = self._read_positions()
                targets = dict(self.target_positions)
                targets[joint] = round(target, 3)
                message = "{} 目标调整为 {:.1f}°".format(joint, target)
                self._set_status(
                    actual_positions=actual,
                    target_positions=targets,
                    last_action=message,
                    last_error=None,
                )
                return True, message
            except Exception as error:
                self._set_status(last_action="关节调整失败", last_error=str(error))
                return False, str(error)
            finally:
                self._set_status(busy=False)

    def record(self):
        with self.lock:
            if self.busy:
                return False, "另一个操作仍在执行"
            if not self.torque_enabled:
                return False, "请先启用调姿并用按钮调整拇指"
            self.busy = True
            recorded = {
                joint: round(float(self.target_positions[joint]), 3)
                for joint in THUMB_JOINTS
            }

        try:
            data = {
                "version": 2,
                "capture_method": "powered_command_targets",
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "joints": recorded,
            }
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self.output_path.with_name(
                self.output_path.name + ".tmp"
            )
            with temporary_path.open("w", encoding="utf-8") as stream:
                yaml.safe_dump(data, stream, sort_keys=False)
            os.replace(temporary_path, self.output_path)
            self._set_status(
                saved_positions=recorded,
                last_action="可靠的拇指蜷缩目标已记录；当前姿态继续保持",
                last_error=None,
            )
            return True, "记录成功；目视确认后点击“全部卸力”"
        except Exception as error:
            self._set_status(last_action="记录失败", last_error=str(error))
            return False, str(error)
        finally:
            self._set_status(busy=False)

    def release(self):
        with self.hardware_lock:
            failed_ids = self.hand.disable_torque()
            try:
                actual = self._read_positions()
            except Exception:
                actual = self.actual_positions
        error = None
        if failed_ids:
            error = "以下舵机未确认卸力: {}".format(failed_ids)
        self._set_status(
            busy=False,
            torque_enabled=False,
            actual_positions=actual,
            target_positions=dict(actual),
            last_action="全部舵机已卸力",
            last_error=error,
        )
        return error is None, error or "全部舵机已卸力"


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
            self._send(
                HTTPStatus.OK, "text/html; charset=utf-8", PAGE.encode("utf-8")
            )
            return
        if self.path == "/status":
            body = json.dumps(
                self.server.state.snapshot(), ensure_ascii=False
            ).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", body)
            return
        self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length) if length else b"{}"
        if self.path == "/enable":
            success, message = self.server.state.enable_adjustment()
        elif self.path == "/adjust":
            try:
                request = json.loads(raw_body.decode("utf-8"))
                success, message = self.server.state.adjust(
                    request.get("joint"), int(request.get("direction", 0))
                )
            except (ValueError, TypeError, json.JSONDecodeError) as error:
                success, message = False, str(error)
        elif self.path == "/record":
            success, message = self.server.state.record()
        elif self.path == "/release":
            success, message = self.server.state.release()
        else:
            self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")
            return
        status = HTTPStatus.OK if success else HTTPStatus.CONFLICT
        body = json.dumps(
            {"ok": success, "message": message}, ensure_ascii=False
        ).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def log_message(self, format, *args):
        print(format % args, flush=True)


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ORCA 拇指蜷缩调姿</title>
<style>
:root{font-family:system-ui,sans-serif;color-scheme:light}body{margin:0;background:#f2f4f6;color:#18212a}main{max-width:820px;margin:auto;padding:22px 14px 40px}h1{margin:0 0 8px;font-size:25px;letter-spacing:0}.status{margin:0 0 16px;color:#46525d}.warning{border-left:4px solid #b9382e;padding:11px 12px;background:#fff1ef;margin-bottom:14px}.toolbar{display:flex;flex-wrap:wrap;gap:9px;margin-bottom:14px}.grid{display:grid;grid-template-columns:repeat(2,minmax(260px,1fr));gap:10px}.joint{background:#fff;border:1px solid #d7dce1;border-radius:8px;padding:13px}.joint h2{margin:0 0 5px;font-size:17px;letter-spacing:0}.meta{color:#5b6670;font-size:14px;min-height:42px}.controls{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:10px}button{min-height:42px;border:1px solid #69747e;border-radius:6px;padding:8px 13px;background:#fff;color:#18212a;font-size:15px;cursor:pointer}button.primary{background:#176636;border-color:#176636;color:#fff}button.adjust{font-size:18px;font-weight:650}button.danger{background:#a82f27;border-color:#a82f27;color:#fff}button:disabled{opacity:.48;cursor:wait}#message{min-height:23px;margin-top:14px;color:#33404b}#error{min-height:23px;color:#a1221a}@media(max-width:610px){.grid{grid-template-columns:1fr}}
</style></head><body><main>
<h1>拇指蜷缩目标调姿</h1>
<p class="status">拇指舵机：<strong id="torque">检查中</strong>　单次步进：<strong id="step">-</strong></p>
<div class="warning">启动调姿后四个拇指舵机会低电流保持。每次只点一下并观察机构；拉线过紧、卡住或方向异常时立即点击“全部卸力”。</div>
<div class="toolbar"><button class="primary" id="enable">开始调姿</button><button id="record">记录当前目标</button><button class="danger" id="release">全部卸力</button></div>
<div class="grid" id="joints"></div><div id="message"></div><div id="error"></div>
</main><script>
const jointNames=['thumb_mcp','thumb_abd','thumb_pip','thumb_dip'];
function fmt(value){return value==null?'-':Number(value).toFixed(1)+'°'}
async function post(path,data){const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data||{})});const result=await response.json();if(!response.ok)throw new Error(result.message);return result}
function render(data){document.getElementById('torque').textContent=data.torque_enabled?'低电流保持中':'已卸力';document.getElementById('step').textContent=fmt(data.step_degrees);document.getElementById('message').textContent=data.last_action||'';document.getElementById('error').textContent=data.last_error||'';let html='';for(const joint of jointNames){const saved=data.saved_positions?data.saved_positions[joint]:null;html+=`<section class="joint"><h2>${joint}</h2><div class="meta">${data.joint_labels[joint]}<br>目标 ${fmt(data.target_positions[joint])}　实际舵机 ${fmt(data.actual_positions[joint])}　已记录 ${fmt(saved)}</div><div class="controls"><button class="adjust" data-joint="${joint}" data-direction="-1">− ${fmt(data.step_degrees)}</button><button class="adjust" data-joint="${joint}" data-direction="1">+ ${fmt(data.step_degrees)}</button></div></section>`}document.getElementById('joints').innerHTML=html;document.querySelectorAll('.adjust').forEach(button=>{button.disabled=data.busy||!data.torque_enabled;button.onclick=()=>action('/adjust',{joint:button.dataset.joint,direction:Number(button.dataset.direction)})});document.getElementById('enable').disabled=data.busy||data.torque_enabled;document.getElementById('record').disabled=data.busy||!data.torque_enabled;document.getElementById('release').disabled=data.busy}
async function refresh(){try{render(await fetch('/status',{cache:'no-store'}).then(response=>response.json()))}catch(error){document.getElementById('error').textContent='页面连接断开'}}
async function action(path,data){document.querySelectorAll('button').forEach(button=>button.disabled=true);try{const result=await post(path,data);document.getElementById('message').textContent=result.message}catch(error){document.getElementById('error').textContent=error.message}await refresh()}
document.getElementById('enable').onclick=()=>action('/enable');document.getElementById('record').onclick=()=>action('/record');document.getElementById('release').onclick=()=>action('/release');refresh();setInterval(refresh,700);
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
    parser.add_argument(
        "--output",
        default=os.path.join(PROJECT_ROOT, "thumb_closed_pose.yaml"),
    )
    parser.add_argument(
        "--pid-file",
        default=os.path.join(PROJECT_ROOT, "run", "thumb_pose_capture.pid"),
    )
    parser.add_argument("--step-deg", type=float, default=2.0)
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
        raise RuntimeError(
            "Missing motor IDs: {} (detected {})".format(missing_ids, found_ids)
        )
    success, message = hand.connect(interactive=False)
    if not success:
        raise RuntimeError(message)
    if not hand.calibrated:
        hand.disconnect()
        raise RuntimeError("ORCA hand is not calibrated")

    failed_ids = hand.disable_torque()
    if failed_ids:
        hand.disconnect()
        raise RuntimeError(
            "Torque disable not acknowledged by motor IDs {}".format(failed_ids)
        )

    state = TuningState(hand, args.output, args.step_deg, args.max_current)
    server = ThreadingHTTPServer((args.host, args.port), WebHandler)
    server.state = state
    stop_event = threading.Event()
    pid_path = Path(args.pid_file)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()) + "\n", encoding="ascii")

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    print("Thumb pose tuning: http://{}:{}/".format(args.host, args.port), flush=True)
    try:
        while not stop_event.wait(0.5):
            pass
    finally:
        state.release()
        server.shutdown()
        server.server_close()
        hand.disconnect()
        try:
            if pid_path.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_path.unlink()
        except FileNotFoundError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
