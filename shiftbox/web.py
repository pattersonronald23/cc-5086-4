"""独立图形入口的服务端：仅用 Python 标准库提供静态图形界面与 JSON API。

启动：``python -m shiftbox.web [--host 127.0.0.1] [--port 8765] [--no-browser]``
根目录的 ``gui.py`` 是等价的顶层入口。浏览器打开后默认载入
《连续三挡的短直道》，可直接油门/拨片操作，也可单步、暂停、
播放推导练习脚本、保存/恢复局面。
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from . import __version__
from .config import PRACTICE_SCENARIO, EngineConfig
from .engine import ShiftboxEngine
from .persistence import load_game, save_game
from .practice import DERIVED_EXPECTED, LITERAL_ANCHORS, prepare_named
from .script import ShiftEvent, StepInput, UP, DOWN

WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
SAVES_DIR = Path(__file__).resolve().parent.parent / "saves"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
SAVE_NAME_RE = re.compile(r"^[A-Za-z0-9_\-一-龥]{1,40}$")
MAX_ADVANCE_TICKS = 60


class WebSession:
    """一个浏览器会话对应的仿真器与实时输入状态。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.engine = ShiftboxEngine(EngineConfig(scenario=PRACTICE_SCENARIO))
        self.live_throttle = 0.0
        self.live_brake = 0.0
        self.pending_shifts: list[ShiftEvent] = []
        self.script_mode: Optional[list[StepInput]] = None
        self.script_index = 0
        self.last_save: Optional[str] = None

    # ------------------------------------------------------------------ #
    def reset(self) -> None:
        self.engine = ShiftboxEngine(EngineConfig(scenario=PRACTICE_SCENARIO))
        self.live_throttle = 0.0
        self.live_brake = 0.0
        self.pending_shifts = []
        self.script_mode = None
        self.script_index = 0

    def start_script(self, key: str) -> None:
        cfg, script = prepare_named(key)
        self.engine = ShiftboxEngine(cfg)
        self.live_throttle = 0.0
        self.live_brake = 0.0
        self.pending_shifts = []
        self.script_mode = script
        self.script_index = 0

    def post_shift(self, direction: int) -> None:
        if direction not in (UP, DOWN):
            raise ValueError("direction 必须是 +1 或 -1")
        self.pending_shifts.append(ShiftEvent(direction=direction, source="api"))

    def set_throttle(self, value: float) -> None:
        self.live_throttle = max(0.0, min(1.0, float(value)))

    def set_brake(self, value: float) -> None:
        self.live_brake = max(0.0, min(1.0, float(value)))

    def _next_input(self) -> StepInput:
        if self.script_mode is not None:
            if self.script_index < len(self.script_mode):
                inp = self.script_mode[self.script_index]
                self.script_index += 1
                if self.script_index >= len(self.script_mode):
                    self.script_mode = None
                return inp
            self.script_mode = None
        shifts = self.pending_shifts
        self.pending_shifts = []
        return StepInput(throttle=self.live_throttle, brake=self.live_brake,
                         shifts=shifts)

    def advance(self, ticks: int) -> Dict[str, Any]:
        ticks = max(1, min(MAX_ADVANCE_TICKS, int(ticks)))
        for _ in range(ticks):
            self.engine.step(self._next_input())
        return self.snapshot()

    def step_once(self) -> Dict[str, Any]:
        self.engine.step(self._next_input())
        return self.snapshot()

    # ------------------------------------------------------------------ #
    def save_slot(self, name: str) -> Path:
        if not SAVE_NAME_RE.match(name):
            raise ValueError("存档名只允许 1-40 位字母、数字、下划线、连字符或中文")
        SAVES_DIR.mkdir(parents=True, exist_ok=True)
        path = SAVES_DIR / f"{name}.json"
        save_game(path, self.engine, extra={"slot": name, "entry": "web"})
        self.last_save = str(path)
        return path

    def load_slot(self, name: str) -> Dict[str, Any]:
        if not SAVE_NAME_RE.match(name):
            raise ValueError("存档名非法")
        path = SAVES_DIR / f"{name}.json"
        if not path.exists():
            raise FileNotFoundError(f"存档不存在: {name}")
        loaded = load_game(path)
        self.engine = loaded.engine
        self.live_throttle = float(self.engine.throttle)
        self.live_brake = float(self.engine.brake)
        self.pending_shifts = []
        self.script_mode = None
        self.script_index = 0
        self.last_save = str(path)
        return self.snapshot()

    def list_slots(self) -> list[Dict[str, Any]]:
        if not SAVES_DIR.exists():
            return []
        slots = []
        for path in sorted(SAVES_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime,
                           reverse=True):
            summary: Dict[str, Any] = {"name": path.stem, "mtime": path.stat().st_mtime}
            try:
                game = load_game(path)
                e = game.engine
                summary.update({
                    "tick": e.tick, "gear": e.gear,
                    "scenario_id": e.scenario.scenario_id,
                    "bound_input": e.gear_bound_input_id,
                    "title": e.scenario.title,
                })
            except Exception as exc:  # 损坏存档不应让列表接口失败
                summary["error"] = str(exc)
            slots.append(summary)
        return slots

    # ------------------------------------------------------------------ #
    def snapshot(self) -> Dict[str, Any]:
        e = self.engine
        return {
            "ok": True,
            "version": __version__,
            "tick": e.tick,
            "time_s": round(e.time_s, 4),
            "x_m": round(e.x_m, 3),
            "track_length_m": e.scenario.straight_length_m,
            "speed_mps": round(e.v_mps, 4),
            "speed_kmh": round(e.v_mps * 3.6, 2),
            "rpm": round(e.rpm, 1),
            "redline_rpm": e.cfg.redline_rpm,
            "idle_rpm": e.cfg.idle_rpm,
            "gear": e.gear,
            "phase": e.phase,
            "throttle": round(e.throttle, 3),
            "brake": round(e.brake, 3),
            "live_throttle": round(self.live_throttle, 3),
            "shift_ticks_left": e.shift_ticks_left,
            "shift_cycle_ticks": e.cfg.shift_ticks,
            "active": _request_dict(e.active),
            "queued": _request_dict(e.queued),
            "queued_extra_presses": e.queued_extra_presses,
            "clutch_generation": e.clutch_generation,
            "resent_edge_count": e.resent_edge_count,
            "gear_bound_input_id": e.gear_bound_input_id,
            "gear_sequence": e.gear_sequence(),
            "max_rpm": round(e.max_rpm(), 1),
            "finished": e.finished,
            "script_mode": self.script_mode is not None,
            "script_index": self.script_index,
            "script_length": len(self.script_mode) if self.script_mode else 0,
            "pending_shifts": [s.event_id or f"pending-{i}"
                               for i, s in enumerate(self.pending_shifts)],
            "pulses": [p.to_dict() for p in e.pulses],
            "events": [ev.to_dict() for ev in e.events[-120:]],
            "recent_telemetry": [
                {"tick": t.tick, "speed_kmh": round(t.speed_kmh, 1),
                 "rpm": round(t.rpm, 0), "gear": t.gear, "phase": t.phase}
                for t in e.telemetry[-180:]
            ],
            "scenario": e.scenario.to_dict(),
        }


def _request_dict(req) -> Optional[Dict[str, Any]]:
    if req is None:
        return None
    return {
        "request_id": req.request_id,
        "input_id": req.input_id,
        "direction": req.direction,
        "from_gear": req.from_gear,
        "target_gear": req.target_gear,
        "status": req.status,
        "created_tick": req.created_tick,
        "clutch_generation": req.clutch_generation,
        "predicted_rpm": (round(req.predicted_rpm, 1)
                          if req.predicted_rpm is not None else None),
    }


def create_server(host: str = "127.0.0.1", port: int = 8765,
                  session: Optional[WebSession] = None) -> ThreadingHTTPServer:
    """创建并返回 HTTP 服务器（不启动线程）；测试可传 port=0。"""
    session = session or WebSession()

    class Handler(BaseHTTPRequestHandler):
        server_version = f"Shiftbox/{__version__}"

        def log_message(self, fmt: str, *args: Any) -> None:  # 安静日志
            return

        # -- 工具 -------------------------------------------------------- #
        def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", 0) or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                raise ValueError("请求体不是合法 JSON")
            if not isinstance(data, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return data

        def _serve_static(self, path: str) -> bool:
            if path not in STATIC_FILES:
                return False
            filename, ctype = STATIC_FILES[path]
            file_path = WEBAPP_DIR / filename
            if not file_path.is_file():
                self._send_json({"ok": False, "error": f"缺少前端文件 {filename}"}, 500)
                return True
            self._send_bytes(file_path.read_bytes(), ctype)
            return True

        # -- 路由 -------------------------------------------------------- #
        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if self._serve_static(path):
                    return
                with session.lock:
                    if path == "/api/health":
                        self._send_json({"ok": True, "version": __version__})
                    elif path == "/api/state":
                        self._send_json(session.snapshot())
                    elif path == "/api/expected":
                        self._send_json({
                            "ok": True,
                            "derived": _json_safe(DERIVED_EXPECTED),
                            "anchors": LITERAL_ANCHORS,
                            "scenario": PRACTICE_SCENARIO.to_dict(),
                            "script_keys": ["canonical", "lift_burst", "double_tap",
                                            "pause_resume",
                                            "locked_rpm_15", "locked_rpm_20",
                                            "protection_22"],
                        })
                    elif path == "/api/saves":
                        self._send_json({"ok": True, "slots": session.list_slots()})
                    else:
                        self._send_json({"ok": False, "error": "未找到路径"}, 404)
            except Exception as exc:  # 边界统一错误响应
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                data = self._read_json()
                with session.lock:
                    if path == "/api/reset":
                        session.reset()
                        self._send_json(session.snapshot())
                    elif path == "/api/shift":
                        session.post_shift(int(data.get("direction", 0)))
                        self._send_json(session.snapshot())
                    elif path == "/api/throttle":
                        session.set_throttle(float(data.get("value", 0.0)))
                        self._send_json(session.snapshot())
                    elif path == "/api/brake":
                        session.set_brake(float(data.get("value", 0.0)))
                        self._send_json(session.snapshot())
                    elif path == "/api/step":
                        self._send_json(session.step_once())
                    elif path == "/api/advance":
                        self._send_json(session.advance(int(data.get("ticks", 6))))
                    elif path == "/api/play-script":
                        key = str(data.get("key", "canonical"))
                        session.start_script(key)
                        self._send_json(session.snapshot())
                    elif path == "/api/save":
                        name = str(data.get("name", "quicksave"))
                        path_saved = session.save_slot(name)
                        snap = session.snapshot()
                        snap["saved_path"] = str(path_saved)
                        self._send_json(snap)
                    elif path == "/api/load":
                        name = str(data.get("name", "quicksave"))
                        self._send_json(session.load_slot(name))
                    else:
                        self._send_json({"ok": False, "error": "未找到路径"}, 404)
            except (ValueError, FileNotFoundError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.shiftbox_session = session  # type: ignore[attr-defined]
    return httpd


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float):
        return round(obj, 6)
    return obj


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="shiftbox.web", description="顺序换挡图形入口（浏览器界面）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv)

    httpd = create_server(args.host, args.port)
    url = f"http://{args.host}:{httpd.server_address[1]}/"
    print(f"顺序换挡项目图形入口已启动: {url}")
    print("按 Ctrl+C 停止。界面：连续三挡的短直道，可油门/拨片/单步/暂停/保存载入。")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
