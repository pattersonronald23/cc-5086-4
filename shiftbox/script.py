"""玩家输入：离散拨片事件 + 每个物理步的连续输入向量。

同一个 ``StepInput`` 内可以包含多个按序处理的拨片事件——这对应
“同一物理步放开油门并连点升挡”。脚本既是回放依据，也是保存/恢复时
“原先的输入”的完整载体。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Dict, Iterable, List, Optional, Sequence

UP = +1
DOWN = -1


@dataclass
class ShiftEvent:
    """一次拨片点按。``id`` 是绑定到实际啮合挡位的原始输入标识。"""

    direction: int                      # +1 升挡 / -1 降挡
    event_id: str = ""                  # 全局唯一输入 id（为空时引擎分配）
    source: str = "paddle"              # paddle | script | replay | api

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ShiftEvent":
        return cls(
            direction=int(data["direction"]),
            event_id=data.get("event_id", ""),
            source=data.get("source", "paddle"),
        )


@dataclass
class StepInput:
    """一个物理步（tick）的完整输入。"""

    throttle: float = 0.0               # 0..1 油门开度（本步保持）
    brake: float = 0.0                 # 0..1 制动开度
    shifts: List[ShiftEvent] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "throttle": float(self.throttle),
            "brake": float(self.brake),
            "shifts": [s.to_dict() for s in self.shifts],
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "StepInput":
        return cls(
            throttle=float(data.get("throttle", 0.0)),
            brake=float(data.get("brake", 0.0)),
            shifts=[ShiftEvent.from_dict(s) for s in data.get("shifts", [])],
            note=data.get("note", ""),
        )


class InputLog:
    """全部离散输入的台账：id -> 事件，外加按步记录的脚本。

    每个拨片边沿按 ``event_id`` 去重：首次登记记为新边沿，之后任何同 id
    重发（暂停恢复重放、网络重送、同步抖动重复帧）都标记为 ``duplicate``，
    使请求身份能区分“重送”与“下一次合法换挡”。
    """

    def __init__(self) -> None:
        self.events_by_id: Dict[str, ShiftEvent] = {}
        self.sequence: int = 0

    def register(self, event: ShiftEvent) -> tuple[ShiftEvent, bool]:
        """登记一个拨片边沿，返回 (台账事件, 是否为重发)。

        ``duplicate=True`` 表示该 ``event_id`` 此前已登记并被消费过，
        调用方必须把它当作重送处理，不能再开新的换挡请求。
        """
        if not event.event_id:
            self.sequence += 1
            event.event_id = f"inp-{self.sequence:05d}"
        existing = self.events_by_id.get(event.event_id)
        if existing is not None:
            # 重发同一边沿：返回已登记事件并显式标记，保证保存/恢复后不串号、
            # 也不会把重放帧误当成下一次合法换挡。
            return existing, True
        self.events_by_id[event.event_id] = event
        return event, False

    def get(self, event_id: Optional[str]) -> Optional[ShiftEvent]:
        if event_id is None:
            return None
        return self.events_by_id.get(event_id)

    def to_dict(self) -> dict:
        return {
            "sequence": self.sequence,
            "events": [e.to_dict() for e in self.events_by_id.values()],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "InputLog":
        log = cls()
        log.sequence = int(data.get("sequence", 0))
        for raw in data.get("events", []):
            ev = ShiftEvent.from_dict(raw)
            log.events_by_id[ev.event_id] = ev
        return log


class ScriptBuilder:
    """按步构造练习脚本的小工具。"""

    def __init__(self) -> None:
        self.steps: List[StepInput] = []
        self._seq = 0

    def _eid(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:03d}"

    def hold(self, ticks: int, throttle: float = 1.0, brake: float = 0.0,
             note: str = "") -> "ScriptBuilder":
        for _ in range(ticks):
            self.steps.append(StepInput(throttle=throttle, brake=brake, note=note))
        return self

    def shift_at(self, step_index: int, direction: int = UP,
                 throttle: float = 1.0, event_id: Optional[str] = None,
                 source: str = "script") -> "ScriptBuilder":
        """在第 ``step_index`` 步（0 基）放置一个拨片事件。

        该步的油门/制动同时设置（默认全油），便于描述同一步的复合输入。
        """
        while len(self.steps) <= step_index:
            self.steps.append(StepInput(throttle=throttle))
        if event_id is None:
            event_id = self._eid("up" if direction == UP else "down")
        self.steps[step_index].shifts.append(
            ShiftEvent(direction=direction, event_id=event_id, source=source)
        )
        self.steps[step_index].throttle = throttle
        return self

    def burst_at(self, step_index: int, count: int, direction: int = UP,
                 throttle: float = 0.0, prefix: str = "burst") -> "ScriptBuilder":
        """在同一个物理步连点 ``count`` 次拨片（顺序保留）。"""
        while len(self.steps) <= step_index:
            self.steps.append(StepInput(throttle=throttle))
        for i in range(count):
            self._seq += 1
            self.steps[step_index].shifts.append(
                ShiftEvent(
                    direction=direction,
                    event_id=f"{prefix}-{step_index:03d}-{i + 1}",
                    source="script",
                )
            )
        self.steps[step_index].throttle = throttle
        return self

    def extend(self, steps: Iterable[StepInput]) -> "ScriptBuilder":
        self.steps.extend(list(steps))
        return self

    def build(self) -> List[StepInput]:
        return self.steps
