"""顺序换挡项目：固定步长、确定性的三挡短直道换挡模型。

所有数值都集中在本模块，回归用例用独立公式（轮径、齿比）推导出期望值。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Tuple

# ---- 时间 / 物理步 -------------------------------------------------------
DT_S: float = 1.0 / 60.0          # 一个物理步 = 1/60 s，输入按步结算
SHIFT_TICKS: int = 18              # 离合分离（断扭）持续 18 步 = 0.30 s
PROTECTION_MARGIN_RPM: float = 0.0 # 离合保护红线阈值即硬红线

# ---- 车辆 / 传动 --------------------------------------------------------
WHEEL_RADIUS_M: float = 0.30
WHEEL_DIAMETER_M: float = 2.0 * WHEEL_RADIUS_M   # 0.60 m，独立回推转速用
FINAL_DRIVE_RATIO: float = 3.5
# 三个前进挡的变速箱齿比（顺序挡：1 -> 2 -> 3，不允许跳挡啮合）
GEARBOX_RATIOS: Dict[int, float] = {1: 3.0, 2: 2.0, 3: 1.4}
GEARS: Tuple[int, ...] = (1, 2, 3)

DRIVELINE_EFFICIENCY: float = 0.92
VEHICLE_MASS_KG: float = 1200.0
GRAVITY_MPS2: float = 9.81
ROLLING_COEFF: float = 0.015
AIR_DENSITY_KGPM3: float = 1.225
AIR_CDA_M2: float = 0.60
BRAKE_FORCE_N: float = 12000.0

# ---- 发动机 -------------------------------------------------------------
IDLE_RPM: float = 900.0
REDLINE_RPM: float = 7000.0
MAX_TORQUE_NM: float = 190.0
TORQUE_PLATEAU_LOW_RPM: float = 1500.0
TORQUE_PLATEAU_HIGH_RPM: float = 5500.0
FREE_REV_RATE_RPM_S: float = 5200.0   # 离合分离时发动机自由转速响应


def total_ratio(gear: int) -> float:
    """发动机到车轮的总齿比 = 变速箱齿比 × 主减。"""
    return GEARBOX_RATIOS[gear] * FINAL_DRIVE_RATIO


TOTAL_RATIOS: Dict[int, float] = {g: total_ratio(g) for g in GEARS}
# 1 -> 10.5, 2 -> 7.0, 3 -> 4.9


def kinematic_rpm(speed_mps: float, gear: int) -> float:
    """由车速、轮径、齿比独立推算接合后发动机转速。

    车轮每转前进 ``pi * 轮径`` 米；发动机转速 = 车轮转速 × 总齿比。
    """
    wheel_rev_per_s = speed_mps / (math.pi * WHEEL_DIAMETER_M)
    return wheel_rev_per_s * TOTAL_RATIOS[gear] * 60.0


def torque_curve_nm(rpm: float, throttle: float) -> float:
    """简化但可手算的发动机扭矩曲线。

    节气门开度 0 时给发动机制动扭矩；开度 >0 时在 1500~5500 rpm
    平台输出 190 N·m，两端线性收敛。
    """
    rpm = max(0.0, min(rpm, REDLINE_RPM))
    if rpm < TORQUE_PLATEAU_LOW_RPM:
        drive = 120.0 + (MAX_TORQUE_NM - 120.0) * (
            max(rpm, IDLE_RPM - 300.0) - (IDLE_RPM - 300.0)
        ) / (TORQUE_PLATEAU_LOW_RPM - (IDLE_RPM - 300.0))
        drive = max(90.0, min(MAX_TORQUE_NM, drive))
    elif rpm <= TORQUE_PLATEAU_HIGH_RPM:
        drive = MAX_TORQUE_NM
    else:
        span = REDLINE_RPM - TORQUE_PLATEAU_HIGH_RPM
        drive = MAX_TORQUE_NM * max(
            0.55, 1.0 - 0.45 * (rpm - TORQUE_PLATEAU_HIGH_RPM) / span
        )
    if throttle <= 0.0:
        # 断油/收油后的发动机制动：约 -35 N·m（怠速）到 -63 N·m（红线）
        return -(35.0 + 0.004 * rpm)
    return drive * max(0.0, min(1.0, throttle))


def wheel_force_n(engine_torque_nm: float, gear: int) -> float:
    """车轮接地点牵引力 = 发动机扭矩 × 总齿比 × 传动效率 / 轮半径。"""
    return (
        engine_torque_nm
        * TOTAL_RATIOS[gear]
        * DRIVELINE_EFFICIENCY
        / WHEEL_RADIUS_M
    )


# ---- 练习场景：连续三挡的短直道 -----------------------------------------
@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    title: str
    straight_length_m: float
    start_gear: int
    description: str

    def to_dict(self) -> dict:
        return {
            "scenario_id": self.scenario_id,
            "title": self.title,
            "straight_length_m": self.straight_length_m,
            "start_gear": self.start_gear,
            "description": self.description,
            "dt_s": DT_S,
            "shift_ticks": SHIFT_TICKS,
            "wheel_diameter_m": WHEEL_DIAMETER_M,
            "wheel_radius_m": WHEEL_RADIUS_M,
            "final_drive_ratio": FINAL_DRIVE_RATIO,
            "gearbox_ratios": dict(GEARBOX_RATIOS),
            "total_ratios": dict(TOTAL_RATIOS),
            "redline_rpm": REDLINE_RPM,
            "idle_rpm": IDLE_RPM,
        }


PRACTICE_SCENARIO = Scenario(
    scenario_id="short-straight-3",
    title="连续三挡的短直道",
    straight_length_m=120.0,
    start_gear=1,
    description=(
        "120 m 短直道，三个顺序前进挡（总齿比 10.5 / 7.0 / 4.9，轮径 0.60 m）。"
        "打开即可从一挡起步，用升挡拨片依次并入二挡、三挡。"
    ),
)

SCENARIOS: Dict[str, Scenario] = {PRACTICE_SCENARIO.scenario_id: PRACTICE_SCENARIO}


@dataclass
class EngineConfig:
    """可调参数（测试用），默认全部取自常量。"""

    dt_s: float = DT_S
    shift_ticks: int = SHIFT_TICKS
    redline_rpm: float = REDLINE_RPM
    idle_rpm: float = IDLE_RPM
    speed_lock_mps: float | None = None
    start_gear: int | None = None
    scenario: Scenario = field(default_factory=lambda: PRACTICE_SCENARIO)
