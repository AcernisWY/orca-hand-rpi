"""Serve a guarded one-joint recalibration page for ORCA motor 16."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import tempfile
import threading
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

from orca_core import OrcaHand
from orca_core.hardware.feetech_client import FeetechClient


TARGET_JOINT = "middle_mcp"
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class CalibrationState:
    def __init__(self, hand, real_calibration_path):
        self.hand = hand
        self.real_calibration_path = Path(real_calibration_path)
        self.session_calibration_path = Path(hand.config.calibration_path)
        self.lock = threading.Lock()
        self.busy = False
        self.current_step = None
        self.committed = False
        self.last_action = "已连接，全部舵机已卸力"
        self.last_error = None
        self.stop_requested = False
        self._generation = 0
        self._run_done = False
        self._joint_recorded = False

    def snapshot(self):
        with self.lock:
            return {
                "connected": True,
                "busy": self.busy,
                "current_step": self.current_step,
                "committed": self.committed,
                "last_action": self.last_action,
                "last_error": self.last_error,
                "joint": TARGET_JOINT,
                "motor_id": int(self.hand.config.joint_to_motor_map[TARGET_JOINT]),
                "calibration_current": int(self.hand.config.calibration_current),
            }

    def _set_status(self, **values):
        with self.lock:
            for key, value in values.items():
                setattr(self, key, value)

    def _on_progress(self, event):
        event_name = event.get("event")
        if event_name == "step_started":
            direction = event.get("joints", {}).get(TARGET_JOINT, "")
            direction_text = "屈曲限位" if direction == "flex" else "伸展限位"
            step_number = int(event.get("index", 0)) + 1
            total = int(event.get("total", 2))
            self._set_status(
                current_step="步骤 {}/{}：{}".format(
                    step_number, total, direction_text
                ),
                last_action="16 号舵机正在低电流寻找{}".format(direction_text),
            )
        elif event_name == "limit_recorded":
            self._set_status(last_action="已记录一个机械限位")
        elif event_name == "joint_calibrated":
            if event.get("joint") == TARGET_JOINT:
                self._joint_recorded = True
                self._set_status(last_action="middle_mcp 行程比例已计算")
        elif event_name == "calibration_done":
            self._run_done = True
            self._set_status(last_action="标定运动完成，正在校验结果")
        elif event_name == "calibration_aborted":
            self._set_status(last_action="标定已中止，正在卸力")
        elif event_name in (
            "offset_calibration_failed",
            "torque_release_failed",
            "cleanup_failed",
        ):
            self._set_status(last_error="标定事件失败：{}".format(event_name))

    def start(self):
        with self.lock:
            if self.busy or self.hand.task_running:
                return False, "标定仍在运行"
            self.busy = True
            self.current_step = "正在准备"
            self.committed = False
            self.last_action = "准备重新标定 middle_mcp / 电机16"
            self.last_error = None
            self.stop_requested = False
            self._run_done = False
            self._joint_recorded = False
            self._generation += 1
            generation = self._generation

        try:
            self.hand.disable_torque()
            self.hand.calibrate(
                blocking=False,
                joints=[TARGET_JOINT],
                progress_callback=self._on_progress,
            )
            task_thread = self.hand._task_thread
            if task_thread is None:
                raise RuntimeError("标定任务未能启动")
            threading.Thread(
                target=self._monitor,
                args=(generation, task_thread),
                daemon=True,
            ).start()
            return True, "16 号舵机标定已启动"
        except Exception as error:
            self.hand.disable_torque()
            self._set_status(
                busy=False,
                current_step=None,
                last_action="标定启动失败，全部舵机已卸力",
                last_error=str(error),
            )
            return False, str(error)

    def _monitor(self, generation, task_thread):
        task_thread.join()
        failed_ids = self.hand.disable_torque()
        with self.lock:
            if generation != self._generation:
                return
            success = (
                self._run_done
                and self._joint_recorded
                and not self.stop_requested
                and not failed_ids
            )
            self.busy = False
            self.current_step = None

        if not success:
            error = None
            if failed_ids:
                error = "以下舵机未确认卸力：{}".format(failed_ids)
            self._set_status(
                last_action="标定未完成，原校准文件保持不变",
                last_error=error or self.last_error,
            )
            return

        try:
            self._commit()
            self._set_status(
                committed=True,
                last_action="middle_mcp 已重新标定并写入正式校准文件，全部舵机已卸力",
                last_error=None,
            )
        except Exception as error:
            self._set_status(
                committed=False,
                last_action="标定完成，但正式文件提交失败",
                last_error=str(error),
            )

    def _commit(self):
        if not self.hand.is_calibrated():
            raise RuntimeError("临时校准数据不完整")
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = self.real_calibration_path.with_name(
            self.real_calibration_path.name
            + ".bak-before-middle-mcp-recalibration-"
            + timestamp
        )
        shutil.copy2(self.real_calibration_path, backup_path)
        staged_path = self.real_calibration_path.with_name(
            self.real_calibration_path.name + ".codex.tmp"
        )
        shutil.copy2(self.session_calibration_path, staged_path)
        os.replace(staged_path, self.real_calibration_path)

    def emergency_stop(self):
        with self.lock:
            self.stop_requested = True
            self.last_action = "正在停止标定并卸力"
        stopped = self.hand.stop_task(timeout=3.0)
        failed_ids = self.hand.disable_torque()
        error = None
        if not stopped:
            error = "标定线程仍在退出，请保持机构无阻挡"
        if failed_ids:
            error = "以下舵机未确认卸力：{}".format(failed_ids)
        self._set_status(
            last_action="标定已停止，全部舵机已卸力",
            last_error=error,
        )
        return error is None, error or "标定已停止，全部舵机已卸力"

    def shutdown(self):
        self.hand.stop_task(timeout=5.0)
        self.hand.disable_torque()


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
        if length:
            self.rfile.read(length)
        if self.path == "/calibrate":
            success, message = self.server.state.start()
        elif self.path == "/stop":
            success, message = self.server.state.emergency_stop()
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
<title>ORCA 电机16重新标定</title>
<style>
body{margin:0;background:#f2f4f6;color:#17212a;font:16px system-ui,sans-serif}main{max-width:680px;margin:auto;padding:24px 15px 40px}h1{font-size:25px;margin:0 0 8px;letter-spacing:0}.warning{padding:12px;border-left:4px solid #b62f27;background:#fff0ee;line-height:1.6}.panel{margin-top:14px;padding:16px;background:#fff;border:1px solid #d7dce1;border-radius:8px}.meta{color:#53606b;line-height:1.7}#status{min-height:50px;margin:14px 0;color:#33404b}.error{color:#a1221a}button{width:100%;min-height:46px;margin-top:10px;border:1px solid #176636;border-radius:6px;background:#176636;color:#fff;font-size:16px;cursor:pointer}button.stop{background:#a82f27;border-color:#a82f27}button:disabled{opacity:.5;cursor:wait}
</style></head><body><main>
<h1>middle_mcp / 电机16重新标定</h1>
<div class="warning">开始后只有 16 号舵机会以 350 mA 逐步寻找中指根部屈曲和伸展限位。保持机构悬空并持续观察；拉线过紧、卡住或方向异常时立即点击“停止并全部卸力”，必要时直接断电。</div>
<section class="panel"><div class="meta">关节：middle_mcp<br>电机：16<br>标定范围：中指靠近掌心的屈伸关节</div><div id="status">正在连接...</div><button id="start" onclick="startCalibration()">开始重新标定电机16</button><button class="stop" onclick="stopCalibration()">停止并全部卸力</button></section>
</main><script>
async function post(path){const response=await fetch(path,{method:'POST'});const data=await response.json();if(!response.ok)throw new Error(data.message);return data}
async function startCalibration(){try{await post('/calibrate')}catch(error){document.getElementById('status').textContent='启动失败：'+error.message}finally{refresh()}}
async function stopCalibration(){try{await post('/stop')}catch(error){}finally{refresh()}}
function render(state){const status=document.getElementById('status');status.textContent=(state.current_step?state.current_step+' | ':'')+(state.last_error?'错误：'+state.last_error:state.last_action)+' | 标定电流 '+state.calibration_current+' mA';status.className=state.last_error?'error':'';const button=document.getElementById('start');button.disabled=state.busy||state.committed;button.textContent=state.committed?'标定已完成并保存':(state.busy?'标定进行中':'开始重新标定电机16')}
async function refresh(){try{render(await fetch('/status',{cache:'no-store'}).then(response=>response.json()))}catch(error){document.getElementById('status').textContent='页面连接断开'}}
refresh();setInterval(refresh,350);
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
        "--pid-file",
        default=os.path.join(PROJECT_ROOT, "run", "middle_mcp_recalibration.pid"),
    )
    args = parser.parse_args()

    real_config_path = Path(args.config)
    real_calibration_path = real_config_path.with_name("calibration.yaml")
    session_dir = Path(tempfile.mkdtemp(prefix="orca-middle-mcp-calibration-"))
    session_config_path = session_dir / "config.yaml"
    session_calibration_path = session_dir / "calibration.yaml"
    shutil.copy2(real_config_path, session_config_path)
    shutil.copy2(real_calibration_path, session_calibration_path)

    hand = OrcaHand(config_path=str(session_config_path))
    expected_ids = list(hand.config.motor_ids)
    found = FeetechClient.scan_for_motors(
        hand.config.port,
        (min(expected_ids), max(expected_ids)),
        [hand.config.baudrate],
    )
    found_ids = sorted(item["id"] for item in found)
    missing_ids = sorted(set(expected_ids) - set(found_ids))
    if missing_ids:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise RuntimeError(
            "Missing motor IDs: {} (detected {})".format(missing_ids, found_ids)
        )

    success, message = hand.connect(interactive=False)
    if not success:
        shutil.rmtree(session_dir, ignore_errors=True)
        raise RuntimeError(message)
    failed_ids = hand.disable_torque()
    if failed_ids:
        hand.disconnect()
        shutil.rmtree(session_dir, ignore_errors=True)
        raise RuntimeError(
            "Torque disable not acknowledged by motor IDs {}".format(failed_ids)
        )

    state = CalibrationState(hand, real_calibration_path)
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
    print("Middle MCP recalibration: http://{}:{}/".format(args.host, args.port), flush=True)
    try:
        while not stop_event.wait(0.5):
            pass
    finally:
        state.shutdown()
        server.shutdown()
        server.server_close()
        hand.disconnect()
        shutil.rmtree(session_dir, ignore_errors=True)
        try:
            if pid_path.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_path.unlink()
        except FileNotFoundError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
