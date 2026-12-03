"""练习场景：连续三挡的短直道，以及由场景常量推导出的期望值。

回归用例（tests/）与命令行校验都以这里的脚本和 ``DERIVED_EXPECTED``
为唯一事实来源；数值期望值用“轮径 × 齿比”的独立公式在手算层面推导，
再写成字面量（见各测试中的推导注释）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from .config import (
    DRIVELINE_EFFICIENCY,
    GEARBOX_RATIOS,
    MAX_TORQUE_NM,
    REDLINE_RPM,
    SHIFT_TICKS,
    TOTAL_RATIOS,
    WHEEL_DIAMETER_M,
    WHEEL_RADIUS_M,
    EngineConfig,
)
from .engine import ShiftboxEngine
from .script import ScriptBuilder, StepInput, UP, DOWN

PRACTICE_SCENARIO_ID = "short-straight-3"

# ---------------------------------------------------------------------------
# 由已知齿比 / 轮径推导的期望值（手算，单位见键名）
#
# 接合转速公式（独立于引擎实现，只用轮径 D 与总齿比 i）：
#   rpm = v / (pi * D) * i_total * 60
# 平台扭矩 190 N·m、效率 0.92、轮半径 0.30 m 时车轮牵引力：
#   F = 190 * i_total * 0.92 / 0.30
# ---------------------------------------------------------------------------
DERIVED_EXPECTED = {
    "wheel_diameter_m": WHEEL_DIAMETER_M,          # 0.60
    "wheel_radius_m": WHEEL_RADIUS_M,             # 0.30
    "gearbox_ratios": dict(GEARBOX_RATIOS),        # {1: 3.0, 2: 2.0, 3: 1.4}
    "total_ratios": {1: 10.5, 2: 7.0, 3: 4.9},
    "shift_cycle_ticks": SHIFT_TICKS,             # 18
    "redline_rpm": REDLINE_RPM,                   # 7000
    # 锁速 v=15 m/s：v/(pi*0.6)*i*60
    "locked_15_rpm_by_gear": {
        1: 15.0 / (math.pi * 0.60) * 10.5 * 60,   # 5013.3807...
        2: 15.0 / (math.pi * 0.60) * 7.0 * 60,   # 3342.2538...
        3: 15.0 / (math.pi * 0.60) * 4.9 * 60,    # 2339.5777...
    },
    # 锁速 v=20 m/s（72 km/h）
    "locked_20_rpm_by_gear": {
        1: 20.0 / (math.pi * 0.60) * 10.5 * 60,   # 6684.5076...
        2: 20.0 / (math.pi * 0.60) * 7.0 * 60,    # 4456.3384...
        3: 20.0 / (math.pi * 0.60) * 4.9 * 60,    # 3119.4369...
    },
    # 锁速 v=22 m/s（79.2 km/h）：一挡接合转速越红线 -> 保护必须撤销
    "locked_22_rpm_by_gear": {
        1: 22.0 / (math.pi * 0.60) * 10.5 * 60,   # 7352.9584... > 7000
        2: 22.0 / (math.pi * 0.60) * 7.0 * 60,    # 4901.9722...
        3: 22.0 / (math.pi * 0.60) * 4.9 * 60,    # 3431.3806...
    },
    # 平台扭矩下各挡牵引脉冲车轮力（N）
    "plateau_pulse_force_n_by_gear": {
        1: MAX_TORQUE_NM * TOTAL_RATIOS[1] * DRIVELINE_EFFICIENCY / WHEEL_RADIUS_M,
        2: MAX_TORQUE_NM * TOTAL_RATIOS[2] * DRIVELINE_EFFICIENCY / WHEEL_RADIUS_M,
        3: MAX_TORQUE_NM * TOTAL_RATIOS[3] * DRIVELINE_EFFICIENCY / WHEEL_RADIUS_M,
    },
}

# 字面量回归锚点（round 到 3/4 位小数，来自上面的独立公式）
LITERAL_ANCHORS = {
    "locked_20_gear2_rpm": 4456.3384,
    "locked_20_gear3_rpm": 3119.4369,
    "locked_15_gear2_rpm": 3342.2538,
    "locked_15_gear3_rpm": 2339.5777,
    "locked_22_gear1_rpm": 7352.9584,
    "plateau_force_gear1_n": 6118.0,
    "plateau_force_gear2_n": 4078.6667,
    "plateau_force_gear3_n": 2855.0667,
}


# ---------------------------------------------------------------------------
# 练习脚本
# ---------------------------------------------------------------------------
def canonical_script() -> List[StepInput]:
    """标准练习：全油起步，在第 70、140 步干净地各升一挡。

    周期 18 步且请求在步内处理，故升挡事件位于第 s 步时，
    啮合事件刻度恰为 s + 18（70 -> 88，140 -> 158）。
    """
    b = ScriptBuilder()
    b.hold(70, throttle=1.0, note="一挡全油起步")
    b.shift_at(70, UP, event_id="practice-up-1")
    b.hold(70, throttle=1.0, note="二挡加速")
    b.shift_at(140, UP, event_id="practice-up-2")
    b.hold(120, throttle=1.0, note="三挡行驶")
    return b.build()


def lift_burst_script() -> List[StepInput]:
    """同一物理步松开油门并连点 3 次升挡（规格核心场景）。

    第 45 步：throttle=0 + 三个 UP（liftburst-045-1/2/3）。
    第一个开启 1->2 周期；第二个保存为唯一排队请求 2->3；第三个合并。
    """
    b = ScriptBuilder()
    b.hold(45, throttle=1.0, note="全油接近换挡点")
    b.burst_at(45, count=3, direction=UP, throttle=0.0, prefix="liftburst")
    b.hold(150, throttle=0.0, note="松油滑行结算剩余输入")
    return b.build()


def double_tap_interrupt_script() -> List[StepInput]:
    """边界情形：断扭窗口中连续按两次升挡。

    第 30 步 first-up 发起 1->2；第 39 步 d-mid1 是分离中第一次点按
    （保存唯一有效请求 2->3）；第 42 步 d-mid2 第二次点按被合并。
    核查：一次接合只跨入目标挡（48 刻度只啮合到 2，66 刻度才到 3）。
    """
    b = ScriptBuilder()
    b.hold(30, throttle=1.0)
    b.shift_at(30, UP, event_id="d-first")
    b.hold(8, throttle=1.0)
    b.shift_at(39, UP, event_id="d-mid1")
    b.shift_at(42, UP, event_id="d-mid2")
    b.hold(150, throttle=1.0)
    return b.build()


def pause_resume_resent_script() -> List[StepInput]:
    """暂停恢复重发场景：同一条油门轨迹上核验换挡中断与边沿重发。

    第 20 步 ``resume-up`` 发起 1->2，第 38 步周期到期啮合二挡；
    第 40 步模拟“暂停恢复时插入的一次踏板抖动”——同一步先把油门从
    全油抖到 0 再回 1，并把已消费的 ``resume-up`` 边沿重发一次；
    第 41 步是玩家真实的第二次按压（新边沿 ``resume-up-next``）。

    重发边沿必须被忽略（不产生新请求、不开新离合代次），只有新边沿
    才是下一次合法换挡，最终 2->3 且每次接合只跨入目标挡位。
    """
    b = ScriptBuilder()
    b.hold(20, throttle=1.0, note="一挡全油接近换挡点")
    b.shift_at(20, UP, event_id="resume-up", throttle=1.0)
    b.hold(17, throttle=1.0, note="断扭窗口（暂停点之前）")
    # 第 38 步：1->2 接合；第 39 步保持二挡全油
    b.hold(2, throttle=1.0, note="二挡接合后暂停")
    # 第 40 步：恢复瞬间的踏板抖动 + 已消费边沿重发（同一 event_id）
    b.shift_at(40, UP, event_id="resume-up", throttle=0.0, source="replay")
    b.steps[40].note = "暂停恢复：踏板抖动并重发 resume-up（应忽略）"
    # 第 41 步：真实第二次按压，新身份、新离合代次
    b.shift_at(41, UP, event_id="resume-up-next", throttle=1.0)
    b.hold(120, throttle=1.0, note="结算 2->3 并三挡行驶")
    return b.build()


def locked_rpm_script() -> List[StepInput]:
    """锁速直道上的 1->2->3（第 0、30 步各一次升挡）。"""
    b = ScriptBuilder()
    b.shift_at(0, UP, event_id="lock-up-1", throttle=1.0)
    b.hold(30, throttle=1.0)
    b.shift_at(30, UP, event_id="lock-up-2", throttle=1.0)
    b.hold(60, throttle=1.0)
    return b.build()


def protection_script() -> List[StepInput]:
    """锁速 22 m/s、从二挡请求降一挡：预测 7353 rpm 越红线，必须撤销。"""
    b = ScriptBuilder()
    b.shift_at(5, DOWN, event_id="prot-down-1", throttle=1.0)
    b.hold(60, throttle=1.0)
    return b.build()


@dataclass
class ScenarioRun:
    key: str
    title: str
    engine: ShiftboxEngine
    script: List[StepInput]


# key -> (脚本工厂, 默认锁速, 默认初始挡)
_SCRIPT_SPECS = {
    "canonical": (canonical_script, None, None),
    "lift_burst": (lift_burst_script, None, None),
    "double_tap": (double_tap_interrupt_script, None, None),
    "pause_resume": (pause_resume_resent_script, None, None),
    "locked_rpm_15": (locked_rpm_script, 15.0, 1),
    "locked_rpm_20": (locked_rpm_script, 20.0, 1),
    "protection_22": (protection_script, 22.0, 2),
}

PRACTICE_KEYS = tuple(_SCRIPT_SPECS.keys())


def prepare_named(key: str, *, speed_lock: Optional[float] = None,
                  start_gear: Optional[int] = None,
                  redline_rpm: Optional[float] = None) -> tuple[EngineConfig, List[StepInput]]:
    """构造某练习场景的引擎配置与输入脚本（不推进仿真）。"""
    if key not in _SCRIPT_SPECS:
        raise KeyError(f"未知练习场景: {key}")
    script_fn, default_lock, default_gear = _SCRIPT_SPECS[key]
    cfg = EngineConfig(
        speed_lock_mps=speed_lock if speed_lock is not None else default_lock,
        start_gear=start_gear if start_gear is not None else default_gear,
        redline_rpm=redline_rpm if redline_rpm is not None else REDLINE_RPM,
    )
    return cfg, script_fn()


def run_named(key: str, *, speed_lock: Optional[float] = None,
              start_gear: Optional[int] = None,
              redline_rpm: Optional[float] = None) -> ScenarioRun:
    cfg, script = prepare_named(
        key, speed_lock=speed_lock, start_gear=start_gear, redline_rpm=redline_rpm)
    engine = ShiftboxEngine(cfg)
    engine.run_script(script)
    return ScenarioRun(key=key, title=key, engine=engine, script=script)


def all_practice_runs() -> Dict[str, ScenarioRun]:
    return {key: run_named(key) for key in PRACTICE_KEYS}


def engagement_locations(engine: ShiftboxEngine) -> List[Dict[str, object]]:
    """沿短直道列出每次实际啮合：刻度、赛道位置、跨入挡位、绑定输入、代次。

    用于在赛道试车台上逐拍核查“哪一挡真正接合”，并保证一次接合只跨入
    目标挡位（相邻挡位差恒为 1）。
    """
    tel_by_tick = {t.tick: t for t in engine.telemetry}
    out: List[Dict[str, object]] = []
    for ev in engine.engagement_log():
        tel = tel_by_tick.get(ev.tick)
        out.append({
            "tick": ev.tick,
            "x_m": round(tel.x_m, 3) if tel is not None else None,
            "from_gear": ev.data["from_gear"],
            "gear": ev.data["gear"],
            "input_id": ev.data["input_id"],
            "clutch_generation": ev.data.get("clutch_generation"),
        })
    return out


def gear_trace_by_distance(engine: ShiftboxEngine) -> List[Dict[str, object]]:
    """逐拍赛道位置 -> 实际啮合挡位（用于两条轨迹的同位置对照）。"""
    return [{"tick": t.tick, "x_m": round(t.x_m, 3), "gear": t.gear,
             "phase": t.phase} for t in engine.telemetry]


def max_gear_divergence(engine_a: ShiftboxEngine,
                        engine_b: ShiftboxEngine) -> Dict[str, object]:
    """用同一条驾驶输入重跑两版引擎，找出实际啮合挡位差异最大的地点。

    返回最大挡位差及其首个出现位置（刻度 / 赛道位置 / 两侧挡位）。
    """
    trace_a = gear_trace_by_distance(engine_a)
    trace_b = gear_trace_by_distance(engine_b)
    n = min(len(trace_a), len(trace_b))
    worst = {"max_abs_diff": 0, "tick": None, "x_m": None,
             "gear_a": None, "gear_b": None}
    for i in range(n):
        ta, tb = trace_a[i], trace_b[i]
        diff = abs(int(ta["gear"]) - int(tb["gear"]))
        if diff > worst["max_abs_diff"]:
            worst = {"max_abs_diff": diff, "tick": ta["tick"],
                     "x_m": ta["x_m"], "gear_a": ta["gear"],
                     "gear_b": tb["gear"]}
    return worst
