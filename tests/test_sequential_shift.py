"""顺序换挡回归用例：期望值全部由练习场景常量推导（见
``shiftbox/practice.py`` 与 ``test_derived_expectations.py``）。

覆盖题目要求的关键约束：
1. 连续三挡短直道的标准推进与实际啮合读数；
2. 同一步松油门 + 连点升挡，车轮牵引脉冲与实际啮合相符；
3. 离合分离期间只保存一个有效请求；断扭中双按的边界——
   一次接合只跨入目标挡位（不允许 1->3 跳挡）；
4. 锁速直道上用轮径独立推回接合转速；
5. 排队与离合保护同拍的撤销/保留决策，输入重放不过转；
6. 单步推进、停住核查局面、继续后结算剩余输入。
"""

import math
import unittest

from shiftbox.config import (
    DRIVELINE_EFFICIENCY,
    REDLINE_RPM,
    TOTAL_RATIOS,
    WHEEL_DIAMETER_M,
    WHEEL_RADIUS_M,
    EngineConfig,
    kinematic_rpm,
    torque_curve_nm,
)
from shiftbox.engine import ShiftboxEngine, ENGAGED, SHIFTING
from shiftbox.practice import (
    LITERAL_ANCHORS,
    canonical_script,
    double_tap_interrupt_script,
    lift_burst_script,
    locked_rpm_script,
    protection_script,
    run_named,
)
from shiftbox.script import ShiftEvent, StepInput, UP, DOWN


def independent_rpm(v: float, gear: int) -> float:
    return v / (math.pi * WHEEL_DIAMETER_M) * TOTAL_RATIOS[gear] * 60.0


def event_map(engine: ShiftboxEngine, kind: str):
    return [e for e in engine.events if e.kind == kind]


class CanonicalThreeGearTests(unittest.TestCase):
    def test_open_practice_straight_and_run_three_gears(self):
        run = run_named("canonical")
        eng = run.engine
        # 打开场景即是“连续三挡的短直道”，起始一挡
        self.assertEqual(eng.scenario.scenario_id, "short-straight-3")
        self.assertEqual(eng.scenario.straight_length_m, 120.0)
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_sequence(), [1, 2, 3])

        engaged = event_map(eng, "gear_engaged")
        self.assertEqual([e.data["gear"] for e in engaged], [2, 3])
        # 事件刻度由“第 s 步发请求 + 18 步周期”规则推导
        self.assertEqual([e.tick for e in engaged], [88, 158])
        starts = event_map(eng, "shift_started")
        self.assertEqual([e.tick for e in starts], [70, 140])
        for start, engage in zip(starts, engaged):
            self.assertEqual(engage.tick - start.tick, 18)
            # 一次接合只跨相邻一挡，且跨入的正是请求目标
            self.assertEqual(engage.data["gear"] - engage.data["from_gear"], 1)
            self.assertEqual(engage.data["gear"], start.data["target_gear"])

        # 牵引脉冲与实际啮合一一对应，且绑定最初的拨片输入
        self.assertEqual([(p.tick, p.gear, p.input_id) for p in eng.pulses],
                         [(88, 2, "practice-up-1"), (158, 3, "practice-up-2")])
        self.assertEqual(eng.gear_bound_input_id, "practice-up-2")
        self.assertLess(eng.max_rpm(), REDLINE_RPM)

    def test_user_can_repeatedly_tap_paddle_and_read_actual_gear(self):
        """模拟用户手动点按：每次等换挡周期结束再点，最后读出实际三挡。"""
        eng = ShiftboxEngine(EngineConfig())

        def advance(ticks: int, throttle: float = 1.0):
            for _ in range(ticks):
                eng.step(StepInput(throttle=throttle))

        def tap(direction: int, eid: str):
            eng.step(StepInput(throttle=1.0,
                               shifts=[ShiftEvent(direction=direction, event_id=eid)]))

        advance(20)                       # 一挡起步加速
        tap(UP, "manual-up-1")            # 1->2
        advance(25)                       # 足够 18 步周期完成
        self.assertEqual(eng.gear, 2)    # 读出实际啮合挡位
        tap(UP, "manual-up-2")            # 2->3
        advance(25)
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_bound_input_id, "manual-up-2")

        # 三挡再连点升挡：超出范围的请求被撤销，读数仍是三挡
        tap(UP, "manual-up-3")
        advance(5)
        self.assertEqual(eng.gear, 3)
        self.assertTrue(any(e.kind == "request_revoked"
                            and e.data.get("reason") == "range_out"
                            for e in eng.events))

    def test_rapid_five_taps_settle_to_top_gear(self):
        """不等待周期：连续 5 次点按全部落在同一步/窗口内，最终结算到三挡。"""
        eng = ShiftboxEngine(EngineConfig())
        for _ in range(30):
            eng.step(StepInput(throttle=1.0))
        burst = [ShiftEvent(UP, event_id=f"rapid-{i}") for i in range(5)]
        eng.step(StepInput(throttle=1.0, shifts=burst))
        for _ in range(120):
            eng.step(StepInput(throttle=1.0))
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_sequence(), [1, 2, 3])
        # 只有两次真实接合（1->2 活动请求 + 窗口内保存的唯一一个排队请求 2->3）
        self.assertEqual([p.gear for p in eng.pulses], [2, 3])
        # 同一步内第 3~5 次点按没有另存请求，各产生一条合并记录
        coalesced = [e for e in eng.events if e.kind == "request_coalesced"]
        self.assertEqual([e.data["input_id"] for e in coalesced],
                         ["rapid-2", "rapid-3", "rapid-4"])
        self.assertEqual([e.data["extra_presses"] for e in coalesced], [1, 2, 3])


class SameStepLiftBurstTests(unittest.TestCase):
    def setUp(self):
        self.script = lift_burst_script()
        self.eng = ShiftboxEngine(EngineConfig())
        self.eng.run_script(self.script)

    def test_lift_and_three_taps_share_one_physics_step(self):
        burst_step = self.script[45]
        self.assertAlmostEqual(burst_step.throttle, 0.0)
        self.assertEqual(len(burst_step.shifts), 3)
        self.assertTrue(all(s.direction == UP for s in burst_step.shifts))
        self.assertEqual([s.event_id for s in burst_step.shifts],
                         ["liftburst-045-1", "liftburst-045-2", "liftburst-045-3"])

    def test_traction_pulses_match_actually_meshed_gears(self):
        eng = self.eng
        # 脉冲序列与实际啮合严格相符：只有 2、3 挡各一个脉冲，
        # 合并掉的第三次点按（-3）不产生任何脉冲。
        self.assertEqual([p.gear for p in eng.pulses], [2, 3])
        self.assertEqual([p.tick for p in eng.pulses], [63, 81])
        self.assertEqual([p.input_id for p in eng.pulses],
                         ["liftburst-045-1", "liftburst-045-2"])
        self.assertFalse(any(p.input_id == "liftburst-045-3" for p in eng.pulses))

        for p in eng.pulses:
            # 脉冲所用齿比就是实际啮合挡位的总齿比
            self.assertAlmostEqual(p.total_ratio, TOTAL_RATIOS[p.gear])
            # 脉冲转速 = 当时车速与齿比的独立运动学结果
            self.assertAlmostEqual(
                p.reengage_rpm, independent_rpm(p.speed_mps, p.gear), places=6)
            # 脉冲车轮力由扭矩曲线 × 齿比 × 效率 / 轮径独立复算一致
            expected_torque = torque_curve_nm(p.reengage_rpm, p.throttle)
            expected_force = (expected_torque * p.total_ratio * DRIVELINE_EFFICIENCY
                              / WHEEL_RADIUS_M)
            self.assertAlmostEqual(p.engine_torque_nm, expected_torque, places=9)
            self.assertAlmostEqual(p.wheel_force_n, expected_force, places=6)

    def test_no_traction_during_torque_interruption(self):
        for tel in self.eng.telemetry:
            if tel.phase == SHIFTING:
                self.assertEqual(tel.wheel_force_n, 0.0,
                                 f"断扭步 t={tel.tick} 不应有车轮牵引力")
            else:
                self.assertIn(tel.phase, (ENGAGED, SHIFTING))

    def test_pulse_gears_agree_with_engagement_events(self):
        engaged = event_map(self.eng, "gear_engaged")
        self.assertEqual(len(engaged), len(self.eng.pulses))
        for ev, pulse in zip(engaged, self.eng.pulses):
            self.assertEqual(ev.data["gear"], pulse.gear)
            self.assertEqual(ev.tick, pulse.tick)
            self.assertEqual(ev.data["input_id"], pulse.input_id)


class DoubleTapDuringInterruptionTests(unittest.TestCase):
    def test_boundary_one_engagement_enters_only_target_gear(self):
        script = double_tap_interrupt_script()
        eng = ShiftboxEngine(EngineConfig())
        eng.run_script(script)

        engaged = event_map(eng, "gear_engaged")
        # 关键约束的字面量刻度：48 只跨入二挡（first-up 的目标），
        # 66 才由保存的 d-mid1 请求跨入三挡。
        self.assertEqual([(e.tick, e.data["from_gear"], e.data["gear"]) for e in engaged],
                         [(48, 1, 2), (66, 2, 3)])
        for ev in engaged:
            self.assertEqual(ev.data["gear"] - ev.data["from_gear"], 1)
        # 绝不存在一次接合 1->3
        self.assertFalse(any(e.data["from_gear"] == 1 and e.data["gear"] == 3
                             for e in engaged))

        queued_events = event_map(eng, "request_queued")
        self.assertEqual(len(queued_events), 1)
        self.assertEqual(queued_events[0].data["input_id"], "d-mid1")
        self.assertEqual(queued_events[0].data["target_gear"], 3)
        coalesced = event_map(eng, "request_coalesced")
        self.assertEqual(len(coalesced), 1)
        self.assertEqual(coalesced[0].data["input_id"], "d-mid2")
        self.assertEqual(coalesced[0].data["extra_presses"], 1)

        # 同拍决策：48 刻度完成 1->2 接合的同时保留并结算排队请求 2->3
        retained = [e for e in event_map(eng, "request_retained") if e.tick == 48]
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0].data["input_id"], "d-mid1")
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_bound_input_id, "d-mid1")

    def test_pause_at_saved_request_then_resume_settles_remaining_inputs(self):
        """停住核查局面：在排队请求已保存、主动周期未完成时暂停，
        局面不随检查变化；继续后按剩余脚本结算到同样结果。"""
        script = double_tap_interrupt_script()
        eng = ShiftboxEngine(EngineConfig())
        eng.run_script(script[:40])   # 消费到原第 39 步（d-mid1 已保存）

        # —— 停住时核查“连续三挡短直道”的当前局面 ——
        self.assertEqual(eng.tick, 40)
        self.assertEqual(eng.scenario.scenario_id, "short-straight-3")
        self.assertEqual(eng.gear, 1)                 # 尚未接合二挡
        self.assertEqual(eng.phase, SHIFTING)
        self.assertIsNotNone(eng.active)
        self.assertEqual((eng.active.from_gear, eng.active.target_gear), (1, 2))
        self.assertEqual(eng.active.input_id, "d-first")
        self.assertIsNotNone(eng.queued)              # 分离期间保存的唯一请求
        self.assertEqual((eng.queued.from_gear, eng.queued.target_gear), (2, 3))
        self.assertEqual(eng.queued.input_id, "d-mid1")
        self.assertEqual(eng.queued_extra_presses, 0)
        ticks_left = eng.shift_ticks_left
        self.assertEqual(ticks_left, 9)

        snapshot = eng.to_dict()
        for _ in range(3):
            # 不推进、只读取：局面保持稳定
            self.assertEqual(eng.tick, 40)
            self.assertEqual(eng.to_dict()["shift_ticks_left"], ticks_left)
        self.assertEqual(snapshot["gear"], 1)

        # 继续以后按剩余玩家输入结算（不插入额外步，刻度与完整脚本一致）
        eng.run_script(script[40:])
        self.assertEqual(eng.tick, len(script))
        self.assertEqual(eng.gear, 3)
        self.assertEqual(eng.gear_bound_input_id, "d-mid1")
        self.assertEqual([(p.tick, p.gear, p.input_id) for p in eng.pulses],
                         [(48, 2, "d-first"), (66, 3, "d-mid1")])

    def test_single_step_advances_exactly_one_physics_tick(self):
        """单步推进：每次调用只前进一个固定物理步，HUD 读数随之刷新。"""
        eng = ShiftboxEngine(EngineConfig())
        self.assertEqual(eng.tick, 0)
        tel0 = eng.telemetry[-1]
        self.assertEqual(tel0.tick, 0)
        tel1 = eng.step_once()
        self.assertEqual(eng.tick, 1)
        self.assertEqual(tel1.tick, 1)
        self.assertAlmostEqual(tel1.time_s, 1.0 / 60.0, places=9)
        # 单步不注入拨片，挡位/离合状态不变
        self.assertEqual(eng.gear, 1)
        self.assertEqual(eng.phase, ENGAGED)
        # 带拨片的单步：该步受理请求并启动 18 步离合周期
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(UP, event_id="step-up-1")]))
        self.assertEqual(eng.tick, 2)
        self.assertEqual(eng.phase, SHIFTING)
        self.assertEqual(eng.active.target_gear, 2)
        self.assertEqual(eng.shift_ticks_left, 18)
        # 受理当步的推进发生在受理之前，不消耗周期；之后单步 18 次到期接合
        for _ in range(18):
            eng.step_once()
        self.assertEqual(eng.tick, 20)
        self.assertEqual(eng.gear, 2)
        self.assertEqual(eng.pulses[-1].input_id, "step-up-1")
        self.assertEqual(eng.pulses[-1].tick, 19)


class LockedSpeedRpmTests(unittest.TestCase):
    def test_wheel_diameter_independent_recovery_at_20_mps(self):
        run = run_named("locked_rpm_20")
        eng = run.engine
        self.assertEqual([p.tick for p in eng.pulses], [18, 48])
        p2, p3 = eng.pulses
        # 用轮径独立推回，而不是读取引擎内部转速
        self.assertAlmostEqual(p2.reengage_rpm, independent_rpm(20.0, 2), places=9)
        self.assertAlmostEqual(p3.reengage_rpm, independent_rpm(20.0, 3), places=9)
        self.assertAlmostEqual(p2.reengage_rpm, LITERAL_ANCHORS["locked_20_gear2_rpm"], places=3)
        self.assertAlmostEqual(p3.reengage_rpm, LITERAL_ANCHORS["locked_20_gear3_rpm"], places=3)
        # 锁速下脉冲力即平台扭矩推导值
        self.assertAlmostEqual(p2.wheel_force_n, LITERAL_ANCHORS["plateau_force_gear2_n"], places=3)
        self.assertAlmostEqual(p3.wheel_force_n, LITERAL_ANCHORS["plateau_force_gear3_n"], places=3)

    def test_reengage_rpm_scales_with_speed_and_ratio(self):
        r15 = run_named("locked_rpm_15").engine
        r20 = run_named("locked_rpm_20").engine
        for i, gear in enumerate((2, 3)):
            rpm15 = r15.pulses[i].reengage_rpm
            rpm20 = r20.pulses[i].reengage_rpm
            self.assertAlmostEqual(rpm20 / rpm15, 20.0 / 15.0, places=9)
            self.assertAlmostEqual(rpm15, independent_rpm(15.0, gear), places=9)

    def test_helper_matches_documented_formula(self):
        self.assertAlmostEqual(kinematic_rpm(20.0, 2), 4456.33840657307, places=6)


class ClutchProtectionTests(unittest.TestCase):
    def test_unsafe_downshift_revoked_and_replay_never_overrev(self):
        run = run_named("protection_22")
        eng = run.engine
        # 22 m/s 锁速、二挡请求降一挡：独立预测 7352.96 rpm > 7000 红线
        self.assertEqual(eng.gear, 2)
        self.assertEqual(eng.pulses, [])
        revoked = [e for e in eng.events if e.kind == "shift_revoked_protection"]
        self.assertEqual(len(revoked), 1)
        self.assertAlmostEqual(revoked[0].data["predicted_rpm"],
                               LITERAL_ANCHORS["locked_22_gear1_rpm"], places=3)
        self.assertEqual(revoked[0].data["reason"], "clutch_protection_overrev")
        # 输入重放的整条转速轨迹（含初始行）不过转
        self.assertLessEqual(eng.max_rpm(), REDLINE_RPM + 1e-9)
        self.assertTrue(all(t.rpm <= REDLINE_RPM + 1e-9 for t in eng.telemetry))

        # 用同一份输入脚本在新引擎上重放，结论完全一致
        replay = ShiftboxEngine(EngineConfig(speed_lock_mps=22.0, start_gear=2))
        replay.run_script(run.script)
        self.assertEqual(replay.gear, eng.gear)
        self.assertLessEqual(replay.max_rpm(), REDLINE_RPM + 1e-9)
        self.assertEqual(len(replay.revoked_events()), 1)

    def test_completion_tick_protection_can_revoke_active_request(self):
        """同拍触发的另一分支：请求受理时安全，断扭窗口内车速升高，
        接合完成时刻离合保护触发并撤销——保留原挡位。"""
        eng = ShiftboxEngine(EngineConfig(start_gear=2))
        eng.v_mps = 20.0
        eng.step(StepInput(throttle=1.0,
                           shifts=[ShiftEvent(DOWN, event_id="edge-down")]))
        self.assertEqual(eng.active.target_gear, 1)
        # 窗口内把车速锁定到 22 m/s：一挡接合转速 7353 越线
        eng.cfg.speed_lock_mps = 22.0
        for _ in range(18):
            eng.step(StepInput(throttle=1.0))
        self.assertEqual(eng.gear, 2)
        self.assertEqual(eng.phase, ENGAGED)
        self.assertIsNone(eng.active)
        at_engagement = [e for e in eng.events
                         if e.kind == "shift_revoked_protection"
                         and e.data.get("reason") == "clutch_protection_overrev_at_engagement"]
        self.assertEqual(len(at_engagement), 1)
        self.assertLessEqual(eng.max_rpm(), REDLINE_RPM + 1e-9)

    def test_safe_queued_request_is_retained_at_same_tick_as_engagement(self):
        eng = run_named("double_tap").engine
        # tick 48 同拍：active 1->2 接合 + 排队 2->3 被保留结算
        kinds_at_48 = [(e.kind, e.data.get("input_id")) for e in eng.events if e.tick == 48]
        self.assertIn(("gear_engaged", "d-first"), kinds_at_48)
        self.assertIn(("request_retained", "d-mid1"), kinds_at_48)
        self.assertIn(("shift_started", "d-mid1"), kinds_at_48)


class InputReplayDeterminismTests(unittest.TestCase):
    def test_same_script_replays_identical_trace(self):
        script = canonical_script()
        a = ShiftboxEngine(EngineConfig())
        b = ShiftboxEngine(EngineConfig())
        a.run_script(script)
        b.run_script(script)
        self.assertEqual([t.rpm for t in a.telemetry], [t.rpm for t in b.telemetry])
        self.assertEqual([t.speed_mps for t in a.telemetry],
                         [t.speed_mps for t in b.telemetry])
        self.assertEqual(a.to_dict()["events"], b.to_dict()["events"])
        self.assertEqual([p.to_dict() for p in a.pulses],
                         [p.to_dict() for p in b.pulses])


if __name__ == "__main__":
    unittest.main(verbosity=2)
