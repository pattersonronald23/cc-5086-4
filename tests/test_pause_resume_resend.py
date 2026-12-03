"""回放暂停恢复后的拨片边沿重发回归。

故障背景：旧实现里 ``InputLog.register`` 命中已登记 id 时只返回旧事件，
``step`` 随后把已消费边沿再次送入 ``_handle_shift``。暂停保存/恢复或输入
流重放后重发同一边沿，会在恢复点被当成下一次合法换挡：

* ENGAGED 下基于当前挡再开一个周期 -> 实际多升一挡；
* SHIFTING 下污染排队请求 / 合并计数；
* 实际啮合挡位被错绑到重发边沿。

修复后请求身份由两层区分：
1. 拨片边沿序号（input_log 的 event_id 台账）标记重发并忽略；
2. 每个换挡周期绑定离合代次（clutch_generation），新合法换挡才进入下一代。
"""

import unittest

from shiftbox.config import EngineConfig
from shiftbox.engine import ShiftboxEngine, ENGAGED, SHIFTING
from shiftbox.persistence import load_game, save_game
from shiftbox.practice import (
    engagement_locations,
    max_gear_divergence,
    pause_resume_resent_script,
)
from shiftbox.script import ShiftEvent, StepInput, UP


def advance(eng, ticks, throttle=1.0):
    for _ in range(ticks):
        eng.step(StepInput(throttle=throttle))


class PauseResumeResendTests(unittest.TestCase):
    def _engaged_gear2(self):
        eng = ShiftboxEngine(EngineConfig())
        advance(eng, 10)
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(UP, event_id="up-A", source="paddle")]))
        advance(eng, 18)
        self.assertEqual(eng.gear, 2)
        self.assertEqual(eng.tick, 29)
        return eng

    def test_resent_edge_while_engaged_does_not_start_new_cycle(self):
        """最短失败步骤：二挡接合后重发已消费边沿，不得再多升一挡。"""
        restored = ShiftboxEngine.from_dict(self._engaged_gear2().to_dict())
        restored.step(StepInput(throttle=1.0,
                                shifts=[ShiftEvent(UP, event_id="up-A",
                                                   source="replay")]))
        # 第一个写错状态的位置：重发当步不得开启新离合周期
        self.assertEqual(restored.phase, ENGAGED)
        self.assertIsNone(restored.active)
        self.assertEqual(restored.resent_edge_count, 1)
        resent = restored.resent_events()
        self.assertEqual(len(resent), 1)
        self.assertEqual(resent[0].data["input_id"], "up-A")
        advance(restored, 18)
        self.assertEqual(restored.gear, 2)  # 不再多升一挡
        self.assertEqual(restored.gear_sequence(), [1, 2])

    def test_new_edge_after_resend_is_the_next_legal_shift(self):
        """重发与下一次合法换挡必须可区分：只有新边沿能 2->3。"""
        restored = ShiftboxEngine.from_dict(self._engaged_gear2().to_dict())
        gen_before = restored.clutch_generation
        # 重发旧边沿（忽略），代次不变
        restored.step(StepInput(throttle=1.0,
                                shifts=[ShiftEvent(UP, event_id="up-A",
                                                   source="replay")]))
        self.assertEqual(restored.clutch_generation, gen_before)
        # 真实第二次按压：新身份，进入下一离合代次
        restored.step(StepInput(throttle=1.0,
                                shifts=[ShiftEvent(UP, event_id="up-B",
                                                   source="paddle")]))
        self.assertEqual(restored.phase, SHIFTING)
        self.assertEqual(restored.active.input_id, "up-B")
        self.assertEqual(restored.clutch_generation, gen_before + 1)
        advance(restored, 18)
        self.assertEqual(restored.gear, 3)
        self.assertEqual(restored.gear_bound_input_id, "up-B")
        self.assertEqual([(p.gear, p.input_id, p.clutch_generation)
                          for p in restored.pulses],
                         [(2, "up-A", 1), (3, "up-B", 2)])

    def test_resent_edge_during_shifting_does_not_pollute_queue(self):
        """断扭窗口内重发活动请求边沿：不得保存排队请求或增加合并计数。"""
        eng = ShiftboxEngine(EngineConfig())
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(UP, event_id="up-C",
                                              source="paddle")]))
        gen = eng.clutch_generation
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(UP, event_id="up-C",
                                              source="replay")]))
        self.assertIsNone(eng.queued)
        self.assertEqual(eng.queued_extra_presses, 0)
        self.assertEqual(eng.resent_edge_count, 1)
        self.assertEqual(eng.clutch_generation, gen)  # 代次不变
        advance(eng, 17)
        self.assertEqual(eng.gear, 2)
        self.assertEqual(len(eng.pulses), 1)

    def test_duplicate_frame_in_same_step_is_handled_once(self):
        """同一步内的踏板抖动重复帧（相同 id）只受理一次。"""
        eng = ShiftboxEngine(EngineConfig())
        eng.step(StepInput(throttle=1.0, shifts=[
            ShiftEvent(UP, event_id="up-D", source="paddle"),
            ShiftEvent(UP, event_id="up-D", source="paddle"),
        ]))
        self.assertIsNotNone(eng.active)
        self.assertEqual(eng.active.target_gear, 2)
        self.assertIsNone(eng.queued)
        self.assertEqual(eng.resent_edge_count, 1)

    def test_save_restore_then_replay_full_script_has_no_extra_gear(self):
        """存档恢复后用存档原始脚本在全新引擎重放，挡位/绑定与不中断运行一致。"""
        eng = self._engaged_gear2()
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "pause.json"
            save_game(path, eng)
            restored = load_game(path).engine
            self.assertEqual(restored.gear, 2)
            # 全新同场景引擎重放存档中的原始输入（含已消费的 up-A）
            replay = restored.clone_for_replay()
            replay.run_script(restored.script)
        self.assertEqual(replay.gear, 2)
        self.assertEqual(replay.gear_sequence(), [1, 2])
        self.assertEqual(replay.gear_bound_input_id, "up-A")
        # 重放遇到同 id 边沿时识别为重发，而不是再开一次换挡
        self.assertEqual(len(replay.resent_events()), 0)

    def test_pause_resume_practice_scenario_swallows_jitter_resend(self):
        """练习场景 pause_resume：踏板抖动 + 重发被忽略，真实二按才升三挡。"""
        eng = ShiftboxEngine(EngineConfig())
        eng.run_script(pause_resume_resent_script())
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_sequence(), [1, 2, 3])
        self.assertEqual(eng.resent_edge_count, 1)
        self.assertEqual(eng.gear_bound_input_id, "resume-up-next")
        # 每次接合只跨入相邻目标挡，且代次随真实换挡递增
        locs = engagement_locations(eng)
        self.assertEqual([(l["from_gear"], l["gear"]) for l in locs],
                         [(1, 2), (2, 3)])
        self.assertTrue(all(l["gear"] - l["from_gear"] == 1 for l in locs))
        self.assertEqual([l["clutch_generation"] for l in locs], [1, 2])
        self.assertEqual([l["input_id"] for l in locs],
                         ["resume-up", "resume-up-next"])
        # 重发当步的踏板抖动确实写进了同一条油门轨迹
        jitter_step = eng.script[40]
        self.assertEqual(jitter_step.throttle, 0.0)
        self.assertEqual(eng.script[41].throttle, 1.0)

    def test_same_input_replay_max_divergence_is_zero(self):
        """同一条驾驶输入重跑：沿赛道实际啮合挡位最大分歧为 0。"""
        base = ShiftboxEngine(EngineConfig())
        base.run_script(pause_resume_resent_script())
        replay = base.clone_for_replay()
        replay.run_script(base.script)
        divergence = max_gear_divergence(base, replay)
        self.assertEqual(divergence["max_abs_diff"], 0)
        self.assertEqual(replay.gear_sequence(), [1, 2, 3])
        self.assertEqual(replay.gear_bound_input_id, "resume-up-next")

    def test_clutch_generation_roundtrips_through_snapshot(self):
        eng = self._engaged_gear2()
        restored = ShiftboxEngine.from_dict(eng.to_dict())
        self.assertEqual(restored.clutch_generation, eng.clutch_generation)
        self.assertEqual(restored.resent_edge_count, 0)
        # 恢复后的新合法换挡进入下一代
        restored.step(StepInput(throttle=1.0,
                                shifts=[ShiftEvent(UP, event_id="up-E")]))
        self.assertEqual(restored.clutch_generation, eng.clutch_generation + 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
