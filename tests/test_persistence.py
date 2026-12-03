"""保存 / 恢复 + “再次载入连续三挡短直道，挡位仍绑定原先输入”的回归。"""

import json
import unittest
from pathlib import Path

from shiftbox.config import PRACTICE_SCENARIO, EngineConfig
from shiftbox.engine import ShiftboxEngine, SHIFTING
from shiftbox.persistence import SAVE_FORMAT, load_game, replay_saved_script, save_game
from shiftbox.practice import double_tap_interrupt_script, lift_burst_script
from shiftbox.script import ShiftEvent, StepInput, UP


class SaveRestoreTests(unittest.TestCase):
    def test_save_load_roundtrip_preserves_state(self, ):
        script = lift_burst_script()
        eng = ShiftboxEngine(EngineConfig())
        eng.run_script(script)

        with self.subTest("save to tmp json"):
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "save.json"
                returned = save_game(path, eng, extra={"case": "lift-burst"})
                self.assertEqual(returned, path)
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(raw["format"], SAVE_FORMAT)
                self.assertEqual(raw["extra"]["case"], "lift-burst")

                loaded = load_game(path)
                restored = loaded.engine
                self.assertEqual(restored.tick, eng.tick)
                self.assertEqual(restored.gear, eng.gear)
                self.assertEqual(restored.phase, eng.phase)
                self.assertEqual(restored.gear_bound_input_id,
                                 eng.gear_bound_input_id)
                self.assertEqual([p.to_dict() for p in restored.pulses],
                                 [p.to_dict() for p in eng.pulses])
                self.assertEqual(len(restored.script), len(eng.script))
                self.assertEqual(
                    list(restored.input_log.events_by_id.keys()),
                    list(eng.input_log.events_by_id.keys()),
                )

    def test_reload_practice_straight_binding_still_original_input(self):
        """题目核心验收：存档后再次载入三挡短直道，实际啮合挡位绑定的
        仍是原先的玩家输入（同一 input_id、同一方向、同一目标挡）。"""
        eng = ShiftboxEngine(EngineConfig(scenario=PRACTICE_SCENARIO))
        eng.run_script(lift_burst_script())
        original_bound = eng.gear_bound_input_id
        self.assertEqual(original_bound, "liftburst-045-2")

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "practice-save.json"
            save_game(path, eng)

            # 1) 快照恢复：局面与绑定原样回来
            loaded = load_game(path).engine
            self.assertEqual(loaded.scenario.scenario_id, "short-straight-3")
            self.assertEqual(loaded.gear, 3)
            self.assertEqual(loaded.gear_bound_input_id, original_bound)
            bound_event = loaded.input_log.get(original_bound)
            self.assertIsNotNone(bound_event)
            self.assertEqual(bound_event.direction, UP)
            # 该原始输入对应的请求目标正是当前啮合挡
            bound_pulse = [p for p in loaded.pulses if p.input_id == original_bound][0]
            self.assertEqual(bound_pulse.gear, loaded.gear)

            # 2) 再次载入场景（全新引擎）+ 存档中的原先输入脚本重放
            fresh = ShiftboxEngine(EngineConfig(scenario=PRACTICE_SCENARIO))
            fresh.run_script(loaded.script)
            self.assertEqual(fresh.gear, 3)
            self.assertEqual(fresh.gear_bound_input_id, original_bound)
            self.assertEqual(
                [(p.tick, p.gear, p.input_id) for p in fresh.pulses],
                [(p.tick, p.gear, p.input_id) for p in loaded.pulses],
            )

            # 3) persistence 层的重放入口结论一致
            replayed = replay_saved_script(path)
            self.assertEqual(replayed.gear_bound_input_id, original_bound)

    def test_save_mid_shift_restore_and_settle_remaining_inputs(self):
        """在断扭窗口、排队请求已保存时存档；恢复后继续结算剩余输入，
        结果与不中断的完整运行完全一致。"""
        script = double_tap_interrupt_script()
        interrupted = ShiftboxEngine(EngineConfig())
        interrupted.run_script(script[:40])
        self.assertEqual(interrupted.phase, SHIFTING)
        self.assertIsNotNone(interrupted.queued)

        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "mid-shift.json"
            save_game(path, interrupted)

            restored = load_game(path).engine
            self.assertEqual(restored.tick, 40)
            self.assertEqual(restored.gear, 1)
            self.assertEqual(restored.active.input_id, "d-first")
            self.assertEqual(restored.queued.input_id, "d-mid1")
            self.assertEqual(restored.shift_ticks_left, interrupted.shift_ticks_left)

            # 恢复后按剩余脚本继续
            restored.run_script(script[40:])

        full = ShiftboxEngine(EngineConfig())
        full.run_script(script)

        self.assertEqual(restored.gear, full.gear)
        self.assertEqual(restored.gear_bound_input_id, full.gear_bound_input_id)
        self.assertEqual(
            [(p.tick, p.gear, p.input_id) for p in restored.pulses],
            [(p.tick, p.gear, p.input_id) for p in full.pulses],
        )
        self.assertEqual(restored.max_rpm(), full.max_rpm())

    def test_save_accepts_interactive_events_without_ids(self):
        """交互式点按（无预置 id）保存后，id 台账与后续编号继续可用。"""
        eng = ShiftboxEngine(EngineConfig())
        eng.step(StepInput(throttle=1.0))
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(direction=UP)]))  # 引擎分配 id
        self.assertTrue(eng.script[-1].shifts[0].event_id.startswith("inp-"))
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "interactive.json"
            save_game(path, eng)
            restored = load_game(path).engine
            self.assertEqual(
                restored.script[-1].shifts[0].event_id,
                eng.script[-1].shifts[0].event_id,
            )
            # 恢复后新事件拿到的编号不与旧台账冲突
            before = restored.input_log.sequence
            restored.step(StepInput(throttle=1.0, shifts=[ShiftEvent(direction=UP)]))
            new_id = restored.script[-1].shifts[0].event_id
            self.assertTrue(new_id.startswith("inp-"))
            self.assertGreater(restored.input_log.sequence, before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
