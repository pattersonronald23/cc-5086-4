"""根据“连续三挡短直道”的已知齿比与轮径，独立推导期望值。

这些用例不调用引擎的转速实现，而是用最朴素的运动学公式
``rpm = v / (pi * 轮径) * 总齿比 * 60`` 手算/独立复算，
并把关键数值写成字面量锚点，防止模型悄悄漂移。
"""

import math
import unittest

from shiftbox.config import (
    GEARBOX_RATIOS,
    FINAL_DRIVE_RATIO,
    TOTAL_RATIOS,
    WHEEL_DIAMETER_M,
    WHEEL_RADIUS_M,
    REDLINE_RPM,
    torque_curve_nm,
    wheel_force_n,
    kinematic_rpm,
)
from shiftbox.practice import DERIVED_EXPECTED, LITERAL_ANCHORS


def independent_engine_rpm(speed_mps: float, gear: int) -> float:
    """测试侧独立预言机：轮径 + 齿比推回引擎转速。"""
    wheel_circumference = math.pi * WHEEL_DIAMETER_M
    wheel_revolutions_per_second = speed_mps / wheel_circumference
    total_ratio = GEARBOX_RATIOS[gear] * FINAL_DRIVE_RATIO
    return wheel_revolutions_per_second * total_ratio * 60.0


class DerivedConstantsTests(unittest.TestCase):
    def test_gear_ratios_are_the_three_consecutive_gears(self):
        self.assertEqual(tuple(sorted(GEARBOX_RATIOS)), (1, 2, 3))
        self.assertEqual(GEARBOX_RATIOS[1], 3.0)
        self.assertEqual(GEARBOX_RATIOS[2], 2.0)
        self.assertEqual(GEARBOX_RATIOS[3], 1.4)
        self.assertAlmostEqual(WHEEL_DIAMETER_M, 0.60, places=9)
        self.assertAlmostEqual(WHEEL_RADIUS_M, 0.30, places=9)

    def test_total_ratios_multiply_final_drive(self):
        self.assertAlmostEqual(TOTAL_RATIOS[1], GEARBOX_RATIOS[1] * FINAL_DRIVE_RATIO)
        self.assertAlmostEqual(TOTAL_RATIOS[2], 7.0, places=9)
        self.assertAlmostEqual(TOTAL_RATIOS[3], 4.9, places=9)
        self.assertEqual(DERIVED_EXPECTED["total_ratios"], {1: 10.5, 2: 7.0, 3: 4.9})

    def test_revolution_formula_matches_engine_helper(self):
        for v in (0.0, 5.0, 15.0, 20.0, 22.0):
            for g in (1, 2, 3):
                self.assertAlmostEqual(
                    kinematic_rpm(v, g), independent_engine_rpm(v, g), places=9
                )

    def test_locked_speed_20_rpm_literals(self):
        # v=20 m/s -> 车轮每秒转 20/(pi*0.6) ≈ 10.6103 圈
        # 二挡总齿比 7：10.6103*7*60 = 4456.3384
        self.assertAlmostEqual(independent_engine_rpm(20.0, 2), 4456.33840657, places=4)
        self.assertAlmostEqual(
            DERIVED_EXPECTED["locked_20_rpm_by_gear"][2],
            LITERAL_ANCHORS["locked_20_gear2_rpm"], places=4)
        # 三挡总齿比 4.9：3119.4369
        self.assertAlmostEqual(independent_engine_rpm(20.0, 3), 3119.43688460, places=4)
        self.assertAlmostEqual(LITERAL_ANCHORS["locked_20_gear3_rpm"], 3119.4369, places=4)

    def test_locked_speed_15_rpm_literals(self):
        self.assertAlmostEqual(independent_engine_rpm(15.0, 2), 3342.25380493, places=4)
        self.assertAlmostEqual(independent_engine_rpm(15.0, 3), 2339.57766345, places=4)
        self.assertAlmostEqual(LITERAL_ANCHORS["locked_15_gear2_rpm"], 3342.2538, places=4)
        self.assertAlmostEqual(LITERAL_ANCHORS["locked_15_gear3_rpm"], 2339.5777, places=4)

    def test_locked_speed_22_first_gear_exceeds_redline(self):
        rpm_g1 = independent_engine_rpm(22.0, 1)
        self.assertAlmostEqual(rpm_g1, 7352.95837085, places=4)
        self.assertGreater(rpm_g1, REDLINE_RPM)
        self.assertAlmostEqual(LITERAL_ANCHORS["locked_22_gear1_rpm"], 7352.9584, places=4)
        # 同车速下二、三挡仍在红线内
        self.assertLess(independent_engine_rpm(22.0, 2), REDLINE_RPM)
        self.assertLess(independent_engine_rpm(22.0, 3), REDLINE_RPM)

    def test_plateau_traction_pulse_force_literals(self):
        # 平台扭矩 190 N·m 时 F = 190*i*0.92/0.3
        self.assertEqual(torque_curve_nm(3000.0, 1.0), 190.0)
        self.assertAlmostEqual(wheel_force_n(190.0, 1), 6118.0, places=4)
        self.assertAlmostEqual(wheel_force_n(190.0, 2), 4078.6666667, places=4)
        self.assertAlmostEqual(wheel_force_n(190.0, 3), 2855.0666667, places=4)
        self.assertAlmostEqual(LITERAL_ANCHORS["plateau_force_gear2_n"], 4078.6667, places=3)
        self.assertAlmostEqual(LITERAL_ANCHORS["plateau_force_gear3_n"], 2855.0667, places=3)
        # 齿比越大，同扭矩下车轮牵引脉冲越强
        self.assertGreater(wheel_force_n(190.0, 1), wheel_force_n(190.0, 2))
        self.assertGreater(wheel_force_n(190.0, 2), wheel_force_n(190.0, 3))

    def test_lift_throttle_gives_engine_braking_torque(self):
        self.assertLess(torque_curve_nm(3000.0, 0.0), 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
