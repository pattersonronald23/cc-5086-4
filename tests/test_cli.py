"""命令行入口的冒烟与存档往返测试。"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from shiftbox.cli import main


class CliTests(unittest.TestCase):
    def test_verify_passes(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["verify"])
        self.assertEqual(rc, 0, msg=buf.getvalue())
        self.assertIn("全部练习场景不变量自检通过", buf.getvalue())

    def test_practice_canonical_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["practice", "--scenario", "canonical", "--json"])
        self.assertEqual(rc, 0)
        import json
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["scenario"], "canonical")
        self.assertEqual(payload["summary"]["gear"], 3)
        self.assertEqual(payload["summary"]["gear_sequence"], [1, 2, 3])

    def test_save_sample_and_replay_save(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "sample.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc1 = main(["save-sample", str(path)])
                self.assertEqual(rc1, 0)
                self.assertTrue(path.exists())
                rc2 = main(["replay-save", str(path)])
                self.assertEqual(rc2, 0, msg=buf.getvalue())
            out = buf.getvalue()
            self.assertIn("绑定核对: 一致", out)
            self.assertIn("liftburst-045-2", out)

    def test_unknown_scenario_exits_error(self):
        with self.assertRaises(SystemExit):
            main(["practice", "--scenario", "nope"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
