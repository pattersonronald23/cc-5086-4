"""图形入口 HTTP API 与静态资源的回归测试（标准库起真实端口）。"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from shiftbox import web as web_module
from shiftbox.web import WebSession, create_server


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = WebSession()
        cls.httpd = create_server("127.0.0.1", 0, session=cls.session)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)

    def request(self, method: str, path: str, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers,
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                return exc.code, {"raw": raw.decode("utf-8", "replace")}

    def test_static_graphical_entry_served(self):
        # 根路径返回图形界面 HTML（非 JSON），直接用 urllib 取文本
        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            page = resp.read().decode("utf-8")
        self.assertIn("连续三挡的短直道", page)
        self.assertIn("/app.js", page)
        self.assertIn("/styles.css", page)
        for asset in ("/app.js", "/styles.css"):
            with urllib.request.urlopen(self.base + asset, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertGreater(len(resp.read()), 1000)

    def test_frontend_mutating_calls_use_post_body(self):
        # 回归：api(path) 不传 body 时发 GET，而 /api/reset 与 /api/step 只有 POST 路由；
        # 早期版本前端以无 body 调用这两个动作，导致真实浏览器里重置/单步 404 失效。
        app_js = (Path(web_module.__file__).resolve().parent / "webapp" / "app.js").read_text("utf-8")
        self.assertIn('api("/api/reset", {})', app_js)
        self.assertIn('api("/api/step", {})', app_js)
        self.assertNotIn('api("/api/reset")', app_js)
        self.assertNotIn('api("/api/step")', app_js)

    def test_health_and_expected(self):
        status, data = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        status, expected = self.request("GET", "/api/expected")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(expected["anchors"]["locked_20_gear2_rpm"], 4456.3384, places=3)
        self.assertIn("lift_burst", expected["script_keys"])

    def test_live_shift_single_step_flow(self):
        self.request("POST", "/api/reset", {})
        self.request("POST", "/api/throttle", {"value": 1.0})
        status, data = self.request("POST", "/api/shift", {"direction": 1})
        self.assertEqual(status, 200)
        self.assertEqual(data["pending_shifts"], ["pending-0"])
        # 拨片事件在下一步才结算
        status, data = self.request("POST", "/api/step", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["tick"], 1)
        self.assertEqual(data["phase"], "shifting")
        self.assertIsNotNone(data["active"])
        self.assertEqual((data["active"]["from_gear"], data["active"]["target_gear"]), (1, 2))
        self.assertTrue(data["active"]["input_id"].startswith("inp-"))
        self.assertEqual(data["pending_shifts"], [])

    def test_script_playback_burst_through_api(self):
        self.request("POST", "/api/reset", {})
        status, data = self.request("POST", "/api/play-script", {"key": "lift_burst"})
        self.assertEqual(status, 200)
        self.assertTrue(data["script_mode"])
        self.assertEqual(data["script_length"], 196)
        for _ in range(4):
            status, data = self.request("POST", "/api/advance", {"ticks": 60})
            self.assertEqual(status, 200)
        self.assertEqual(data["gear"], 3)
        self.assertEqual(data["gear_bound_input_id"], "liftburst-045-2")
        self.assertEqual([(p["tick"], p["gear"], p["input_id"]) for p in data["pulses"]],
                         [(63, 2, "liftburst-045-1"), (81, 3, "liftburst-045-2")])

    def test_save_and_load_slot_via_api(self, ):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(web_module, "SAVES_DIR", Path(td)):
                self.request("POST", "/api/reset", {})
                self.request("POST", "/api/play-script", {"key": "double_tap"})
                self.request("POST", "/api/advance", {"ticks": 60})
                self.request("POST", "/api/advance", {"ticks": 60})
                status, saved = self.request("POST", "/api/save", {"name": "api-case"})
                self.assertEqual(status, 200)
                self.assertTrue(Path(saved["saved_path"]).exists())
                self.assertEqual(saved["gear"], 3)

                status, slots = self.request("GET", "/api/saves")
                self.assertEqual(status, 200)
                self.assertTrue(any(s["name"] == "api-case" for s in slots["slots"]))

                self.request("POST", "/api/reset", {})
                status, loaded = self.request("POST", "/api/load", {"name": "api-case"})
                self.assertEqual(status, 200)
                self.assertEqual(loaded["gear"], 3)
                self.assertEqual(loaded["gear_bound_input_id"], "d-mid1")

    def test_invalid_inputs_return_400(self):
        status, data = self.request("POST", "/api/shift", {"direction": 9})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])
        status, data = self.request("POST", "/api/load", {"name": "../etc/passwd"})
        self.assertEqual(status, 400)
        status, data = self.request("GET", "/api/nope")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
