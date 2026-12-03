"""顺序换挡项目（sequential shiftbox）。

模块入口：
- ``python -m shiftbox.web``   启动独立图形入口（浏览器图形界面）
- ``python -m shiftbox.cli``  无头练习/重放/校验
- ``python gui.py``           等价于图形入口
- ``python -m unittest discover -s tests``  回归用例
"""

from .config import (
    PRACTICE_SCENARIO,
    SCENARIOS,
    EngineConfig,
    TOTAL_RATIOS,
    WHEEL_DIAMETER_M,
    WHEEL_RADIUS_M,
    REDLINE_RPM,
    kinematic_rpm,
    torque_curve_nm,
    wheel_force_n,
)
from .engine import (
    ENGAGED,
    SHIFTING,
    ShiftboxEngine,
    ShiftRequest,
    TractionPulse,
    Telemetry,
)
from .script import InputLog, ShiftEvent, StepInput, ScriptBuilder, UP, DOWN
from .persistence import save_game, load_game, replay_saved_script, SAVE_FORMAT

__version__ = "1.0.0"

__all__ = [
    "PRACTICE_SCENARIO",
    "SCENARIOS",
    "EngineConfig",
    "TOTAL_RATIOS",
    "WHEEL_DIAMETER_M",
    "WHEEL_RADIUS_M",
    "REDLINE_RPM",
    "kinematic_rpm",
    "torque_curve_nm",
    "wheel_force_n",
    "ENGAGED",
    "SHIFTING",
    "ShiftboxEngine",
    "ShiftRequest",
    "TractionPulse",
    "Telemetry",
    "InputLog",
    "ShiftEvent",
    "StepInput",
    "ScriptBuilder",
    "UP",
    "DOWN",
    "save_game",
    "load_game",
    "replay_saved_script",
    "SAVE_FORMAT",
    "__version__",
]
