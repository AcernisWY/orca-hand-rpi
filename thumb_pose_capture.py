"""Capture a manually posed ORCA thumb while all motor torque is disabled."""

from __future__ import annotations

import argparse
import json
import os
import signal
import statistics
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
    "thumb_mcp": "MCP 根部屈伸",
    "thumb_abd": "ABD 向掌心 / 向外",
    "thumb_pip": "PIP 中部屈伸",
    "thumb_dip": "DIP 指尖屈伸",
}


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class CaptureState:
    def __init__(self, hand: OrcaHand, output_path: str):
        self.hand = hand
        self.output_path = Path(output_path)
        self.lock = threading.Lock()
        self.hardware_lock = threading.Lock()
        self.positions = self._read_positions()
        self.saved_positions = self._load_saved_positions()
        self.last_action = "舵机已卸力，可以手动摆放拇指"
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

    def snapshot(self):
        with self.lock:
            return {
                "connected": True,
                "torque_enabled": False,
                "positions": dict(self.positions),
                "saved_positions": (
                    dict(self.saved_positions) if self.saved_positions else None
                ),
                "joint_labels": dict(JOINT_LABELS),
                "last_action": self.last_action,
                "last_error": self.last_error,
            }

    def _set_status(self, **values):
        with self.lock:
            for key, value in values.items():
                setattr(self, key, value)

    def refresh(self):
        with self.hardware_lock:
            try:
                failed_ids = self.hand.disable_torque()
                if failed_ids:
                    raise RuntimeError("以下舵机未确认卸力: {}".format(failed_ids))
                positions = self._read_positions()
                self._set_status(
                    positions=positions,
                    last_action="当前位置已刷新，舵机保持卸力",
                    last_error=None,
                )
                return True, "当前位置已刷新"
            except Exception as error:
                self._set_status(last_action="读取失败", last_error=str(error))
                return False, str(error)

    def record(self):
        with self.hardware_lock:
            try:
                failed_ids = self.hand.disable_torque()
                if failed_ids:
                    raise RuntimeError("以下舵机未确认卸力: {}".format(failed_ids))
                samples = {joint: [] for joint in THUMB_JOINTS}
                for _ in range(9):
                    positions = self._read_positions()
                    for joint in THUMB_JOINTS:
                        samples[joint].append(positions[joint])
                    time.sleep(0.04)
                recorded = {
                    joint: round(float(statistics.median(values)), 3)
                    for joint, values in samples.items()
                }
                for joint, value in recorded.items():
                    lower, upper = self.hand.config.joint_roms_dict[joint]
                    if value < float(lower) or value > float(upper):
                        raise RuntimeError(
                            "{}={:.2f} 超出安全范围 [{:.2f}, {:.2f}]".format(
                                joint, value, float(lower), float(upper)
                            )
                        )
                data = {
                    "version": 1,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "joints": recorded,
                }
                self.output_path.parent.mkdir(parents=True, exist_ok=True)
                temporary_path = self.output_path.with_name(self.output_path.name + ".tmp")
                with temporary_path.open("w", encoding="utf-8") as stream:
                    yaml.safe_dump(data, stream, sort_keys=False)
                os.replace(temporary_path, self.output_path)
                self._set_status(
                    positions=recorded,
                    saved_positions=recorded,
                    last_action="拇指蜷缩姿态已记录",
                    last_error=None,
                )
                return True, "记录成功；停止采集服务后再启动手势跟随"
            except Exception as error:
                self._set_status(last_action="记录失败", last_error=str(error))
                return False, str(error)

    def release(self):
        with self.hardware_lock:
            failed_ids = self.hand.disable_torque()
        error = None
        if failed_ids:
            error = "以下舵机未确认卸力: {}".format(failed_ids)
        self._set_status(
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
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", PAGE.encode("utf-8"))
            return
        if self.path == "/status":
            body = json.dumps(self.server.state.snapshot(), ensure_ascii=False).encode("utf-8")
            self._send(HTTPStatus.OK, "application/json; charset=utf-8", body)
            return
        self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        if self.path == "/refresh":
            success, message = self.server.state.refresh()
        elif self.path == "/record":
            success, message = self.server.state.record()
        elif self.path == "/release":
            success, message = self.server.state.release()
        else:
            self._send(HTTPStatus.NOT_FOUND, "text/plain", b"not found\n")
            return
        status = HTTPStatus.OK if success else HTTPStatus.CONFLICT
        body = json.dumps({"ok": success, "message": message}, ensure_ascii=False).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", body)

    def log_message(self, format, *args):
        print(format % args, flush=True)


PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ORCA 拇指蜷缩姿态</title>
<style>
:root { color-scheme: light; font-family: system-ui, sans-serif; }
body { margin: 0; background: #f4f5f7; color: #17202a; }
main { max-width: 760px; margin: 0 auto; padding: 24px 16px 40px; }
h1 { margin: 0 0 8px; font-size: 26px; letter-spacing: 0; }
.status { margin: 0 0 18px; color: #45515d; }
.panel { background: #fff; border: 1px solid #d9dee3; border-radius: 8px; padding: 16px; }
.safety { border-left: 4px solid #ba3b2f; padding: 10px 12px; background: #fff3f1; margin-bottom: 16px; }
.grid { display: grid; grid-template-columns: minmax(150px, 1fr) 110px 110px; gap: 0; border-top: 1px solid #d9dee3; border-left: 1px solid #d9dee3; }
.cell { padding: 10px; border-right: 1px solid #d9dee3; border-bottom: 1px solid #d9dee3; min-width: 0; }
.head { font-weight: 650; background: #eef1f4; }
.value { font-variant-numeric: tabular-nums; text-align: right; }
.actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
button { border: 1px solid #68737d; border-radius: 6px; padding: 10px 14px; background: #fff; color: #17202a; font-size: 15px; cursor: pointer; }
button.primary { background: #166534; border-color: #166534; color: #fff; }
button.danger { color: #9f241b; border-color: #c7554a; }
button:disabled { opacity: .55; cursor: wait; }
#message { min-height: 24px; margin-top: 14px; color: #33404b; }
#error { min-height: 24px; margin-top: 4px; color: #a1221a; }
@media (max-width: 560px) { .grid { grid-template-columns: minmax(125px, 1fr) 88px 88px; } .cell { padding: 8px 6px; font-size: 14px; } }
</style>
</head>
<body><main>
<h1>拇指蜷缩姿态采集</h1>
<p class="status">舵机状态：<strong id="torque">检查中</strong></p>
<div class="safety">确认舵机显示“已卸力”后，缓慢手动摆放拇指。不要强推机械限位或拉紧线缆。</div>
<section class="panel">
  <div class="grid" id="positions"></div>
  <div class="actions">
    <button id="refresh">刷新当前位置</button>
    <button class="primary" id="record">记录当前蜷缩姿态</button>
    <button class="danger" id="release">全部卸力</button>
  </div>
  <div id="message"></div><div id="error"></div>
</section>
</main>
<script>
const joints = ['thumb_mcp', 'thumb_abd', 'thumb_pip', 'thumb_dip'];
const buttons = [...document.querySelectorAll('button')];
function fmt(value) { return value == null ? '-' : Number(value).toFixed(2) + '°'; }
async function status() {
  const response = await fetch('/status', {cache: 'no-store'});
  const data = await response.json();
  document.getElementById('torque').textContent = data.torque_enabled ? '上力' : '已卸力';
  let html = '<div class="cell head">关节</div><div class="cell head value">当前</div><div class="cell head value">已记录</div>';
  for (const joint of joints) {
    const saved = data.saved_positions ? data.saved_positions[joint] : null;
    html += `<div class="cell">${data.joint_labels[joint]}</div><div class="cell value">${fmt(data.positions[joint])}</div><div class="cell value">${fmt(saved)}</div>`;
  }
  document.getElementById('positions').innerHTML = html;
  document.getElementById('message').textContent = data.last_action || '';
  document.getElementById('error').textContent = data.last_error || '';
}
async function action(path) {
  buttons.forEach(button => button.disabled = true);
  try {
    const response = await fetch(path, {method: 'POST'});
    const data = await response.json();
    document.getElementById(response.ok ? 'message' : 'error').textContent = data.message;
    await status();
  } catch (error) {
    document.getElementById('error').textContent = String(error);
  } finally {
    buttons.forEach(button => button.disabled = false);
  }
}
document.getElementById('refresh').onclick = () => action('/refresh');
document.getElementById('record').onclick = () => action('/record');
document.getElementById('release').onclick = () => action('/release');
status(); setInterval(status, 1000);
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
        "--output", default=os.path.join(PROJECT_ROOT, "thumb_closed_pose.yaml")
    )
    parser.add_argument(
        "--pid-file",
        default=os.path.join(PROJECT_ROOT, "run", "thumb_pose_capture.pid"),
    )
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

    failed_ids = hand.disable_torque()
    if failed_ids:
        hand.disconnect()
        raise RuntimeError("Torque disable not acknowledged by motor IDs {}".format(failed_ids))

    state = CaptureState(hand, args.output)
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
    print("Thumb pose capture: http://{}:{}/".format(args.host, args.port), flush=True)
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
