"""顺序换挡核心：确定性固定步长仿真。

状态机
------
``ENGAGED``  离合接合，发动机转速由车速 × 齿比（× 轮径）唯一决定，
             车轮收到 powertrain 牵引力。
``SHIFTING`` 离合分离 / 断扭窗口（固定 ``SHIFT_TICKS`` 步），车轮牵引力
             为 0；窗口内最多保存 **一个** 有效排队请求，多余点按记为
             coalesced。窗口结束只把当前请求跨入它自己的目标挡位
             （一次接合只跨一个挡），随后结算保存的排队请求。

离合保护
--------
任何请求在受理和接合完成两个时刻都用“当前车速 + 目标齿比 + 轮径”
独立推算接合转速；超过红线即撤销该请求并记录 ``shift_revoked``，
因此输入重放的发动机转速轨迹不可能越过红线。
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from .config import (
    DRIVELINE_EFFICIENCY,
    BRAKE_FORCE_N,
    EngineConfig,
    GRAVITY_MPS2,
    GEARS,
    IDLE_RPM,
    PRACTICE_SCENARIO,
    ROLLING_COEFF,
    AIR_CDA_M2,
    AIR_DENSITY_KGPM3,
    REDLINE_RPM,
    SHIFT_TICKS,
    TOTAL_RATIOS,
    VEHICLE_MASS_KG,
    WHEEL_RADIUS_M,
    SCENARIOS,
    kinematic_rpm,
    torque_curve_nm,
    wheel_force_n,
)
from .script import InputLog, ShiftEvent, StepInput, UP, DOWN

ENGAGED = "engaged"
SHIFTING = "shifting"

REQ_ACTIVE = "active"
REQ_QUEUED = "queued"
REQ_ENGAGED = "engaged"
REQ_CANCELLED = "cancelled"
REQ_COALESCED = "coalesced"


@dataclass
class ShiftRequest:
    request_id: str
    input_id: str
    direction: int
    from_gear: int
    target_gear: int
    created_tick: int
    status: str = REQ_ACTIVE
    cancel_reason: Optional[str] = None
    engaged_tick: Optional[int] = None
    predicted_rpm: Optional[float] = None
    # 受理该请求时所处的离合代次：同一周期内的活动/排队请求共享代次，
    # 新合法换挡开启下一代次；重发边沿不会产生新代次。
    clutch_generation: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ShiftRequest":
        return cls(**data)


@dataclass
class EngineEvent:
    tick: int
    kind: str
    message: str
    data: Dict[str, Any] = field(default_factory=dict)
    seq: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TractionPulse:
    """离合完成接合、齿轮实际啮合瞬间发给车轮的牵引脉冲。"""

    pulse_seq: int
    tick: int
    gear: int
    request_id: str
    input_id: str
    speed_mps: float
    reengage_rpm: float
    throttle: float
    engine_torque_nm: float
    total_ratio: float
    wheel_torque_nm: float
    wheel_force_n: float
    clutch_generation: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Telemetry:
    tick: int
    time_s: float
    x_m: float
    speed_mps: float
    speed_kmh: float
    rpm: float
    gear: int
    phase: str
    throttle: float
    brake: float
    wheel_force_n: float
    shift_ticks_left: int
    queued_target: Optional[int]

    def to_dict(self) -> dict:
        return asdict(self)


class ShiftboxEngine:
    """单实例顺序换挡仿真器。所有时间推进只通过 :meth:`step`。"""

    def __init__(self, config: Optional[EngineConfig] = None) -> None:
        self.cfg = config or EngineConfig()
        sc = self.cfg.scenario
        self.scenario = sc

        self.tick: int = 0
        self.time_s: float = 0.0
        self.x_m: float = 0.0
        self.v_mps: float = float(self.cfg.speed_lock_mps) if self.cfg.speed_lock_mps is not None else 0.0

        self.throttle: float = 0.0
        self.brake: float = 0.0

        self.gear: int = int(self.cfg.start_gear or sc.start_gear)
        self.phase: str = ENGAGED
        self.shift_ticks_left: int = 0

        self.active: Optional[ShiftRequest] = None
        self.queued: Optional[ShiftRequest] = None
        self.queued_extra_presses: int = 0

        self.gear_bound_input_id: Optional[str] = None
        self.request_seq: int = 0
        self.pulse_seq: int = 0
        self.event_seq: int = 0
        # 离合代次：每开启一个新的断扭周期 +1，绑定到该周期受理的请求；
        # 与拨片边沿序号（input_log）一起区分重送与下一次合法换挡。
        self.clutch_generation: int = 0
        self.resent_edge_count: int = 0

        self.input_log = InputLog()
        self.script: List[StepInput] = []
        self.telemetry: List[Telemetry] = []
        self.events: List[EngineEvent] = []
        self.pulses: List[TractionPulse] = []

        self.finished: bool = False
        self.finish_tick: Optional[int] = None

        # 初始转速：锁速模式下直接由齿比推出，否则怠速。
        if self.cfg.speed_lock_mps is not None:
            self.rpm: float = kinematic_rpm(self.v_mps, self.gear)
        else:
            self.rpm = float(self.cfg.idle_rpm)

        self._emit("engine_initialized", f"场景《{sc.title}》就绪，起始挡位 {self.gear}",
                   {"scenario_id": sc.scenario_id, "gear": self.gear,
                    "speed_lock_mps": self.cfg.speed_lock_mps})
        self._record_telemetry(wheel_force_n=0.0)

    # ------------------------------------------------------------------ #
    # 事件与日志
    # ------------------------------------------------------------------ #
    def _emit(self, kind: str, message: str, data: Optional[dict] = None) -> EngineEvent:
        self.event_seq += 1
        ev = EngineEvent(tick=self.tick, kind=kind, message=message,
                         data=data or {}, seq=self.event_seq)
        self.events.append(ev)
        return ev

    def _next_request_id(self) -> str:
        self.request_seq += 1
        return f"req-{self.request_seq:05d}"

    def protection_check(self, target_gear: int, speed_mps: Optional[float] = None
                         ) -> tuple[bool, float]:
        """独立推算目标挡接合转速并对照红线。返回 (是否允许, 预测转速)。"""
        v = self.v_mps if speed_mps is None else speed_mps
        pred = kinematic_rpm(v, target_gear)
        allowed = (
            target_gear in GEARS
            and pred <= self.cfg.redline_rpm
            and pred >= 0.0
        )
        return allowed, pred

    # ------------------------------------------------------------------ #
    # 主推进
    # ------------------------------------------------------------------ #
    def step(self, step_input: Optional[StepInput] = None) -> Telemetry:
        """推进恰好一个物理步。

        顺序：登记/应用本步输入（含同批拨片）→ 结算离合窗口 →
        发动机/车辆积分 → 记录遥测。
        """
        inp = step_input or StepInput()
        # 复制一份入脚本，避免调用方事后修改污染记录
        recorded = StepInput(
            throttle=inp.throttle, brake=inp.brake,
            shifts=[ShiftEvent(direction=s.direction, event_id=s.event_id,
                               source=s.source) for s in inp.shifts],
            note=inp.note,
        )
        self.script.append(recorded)

        self.throttle = max(0.0, min(1.0, float(inp.throttle)))
        self.brake = max(0.0, min(1.0, float(inp.brake)))

        # 先结算上一周期：到期的离合窗口在此刻完成啮合/保护判定并结算排队请求；
        # 再处理本步输入——到期步上到达的拨片看到的是重新接合的状态，会开启新周期。
        self._update_clutch_cycle()

        for raw_event in recorded.shifts:
            event, duplicate = self.input_log.register(raw_event)
            if duplicate:
                # 同一拨片边沿的重发（暂停恢复重放 / 网络重送 / 同步抖动帧）：
                # 该输入此前已受理并绑定过请求，绝不能再开启下一次换挡，
                # 否则会在恢复点多升一挡并把实际挡位错绑到重送边沿。
                self.resent_edge_count += 1
                self._emit(
                    "input_edge_resent",
                    f"拨片边沿 {event.event_id} 为重发（{event.source}），"
                    f"该输入已受理过，本次忽略，不产生新换挡请求",
                    {"input_id": event.event_id, "direction": event.direction,
                     "source": event.source, "tick": self.tick,
                     "resent_count": self.resent_edge_count,
                     "clutch_generation": self.clutch_generation},
                )
                continue
            self._handle_shift(event)

        wheel_force = self._integrate()
        self.tick += 1
        self.time_s = self.tick * self.cfg.dt_s

        if not self.finished and self.x_m >= self.scenario.straight_length_m:
            self.finished = True
            self.finish_tick = self.tick
            self._emit("straight_finished",
                       f"到达短直道终点 {self.scenario.straight_length_m:.0f} m",
                       {"x_m": self.x_m, "tick": self.tick, "gear": self.gear})

        tel = self._record_telemetry(wheel_force_n=wheel_force)
        return tel

    def run_script(self, script: List[StepInput], max_steps: Optional[int] = None
                   ) -> List[Telemetry]:
        """按脚本逐"步"重放（输入重放的主入口）。"""
        out: List[Telemetry] = []
        for i, inp in enumerate(script):
            if max_steps is not None and i >= max_steps:
                break
            out.append(self.step(inp))
        return out

    def step_once(self) -> Telemetry:
        """单步推进：使用当前保持的油门/制动，不注入新拨片。"""
        return self.step(StepInput(throttle=self.throttle, brake=self.brake))

    # ------------------------------------------------------------------ #
    # 换挡请求处理（排队 / 保护 / 合并）
    # ------------------------------------------------------------------ #
    def _handle_shift(self, event: ShiftEvent) -> None:
        direction = event.direction
        if direction not in (UP, DOWN):
            self._emit("shift_ignored", f"非法拨片方向 {direction}",
                       {"input_id": event.event_id})
            return

        if self.phase == ENGAGED:
            target = self.gear + direction
            req = ShiftRequest(
                request_id=self._next_request_id(),
                input_id=event.event_id,
                direction=direction,
                from_gear=self.gear,
                target_gear=target,
                created_tick=self.tick,
            )
            self._start_or_reject(req, reason_context="paddle")
            return

        # 离合分离窗口内：只保存一个有效排队请求
        base = self.active.target_gear if self.active is not None else self.gear
        target = base + direction
        if self.queued is not None:
            self.queued_extra_presses += 1
            self._emit(
                "request_coalesced",
                f"断扭中再次点按{'升' if direction == UP else '降'}挡，"
                f"已有排队请求 {self.queued.target_gear} 挡，本次点按合并（不另存）",
                {"input_id": event.event_id, "queued_request_id": self.queued.request_id,
                 "queued_target": self.queued.target_gear,
                 "extra_presses": self.queued_extra_presses,
                 "tick": self.tick},
            )
            return

        req = ShiftRequest(
            request_id=self._next_request_id(),
            input_id=event.event_id,
            direction=direction,
            from_gear=base,
            target_gear=target,
            created_tick=self.tick,
            status=REQ_QUEUED,
            clutch_generation=self.clutch_generation,
        )
        if target not in GEARS:
            req.status = REQ_CANCELLED
            req.cancel_reason = "range_out"
            self._emit("request_revoked",
                       f"排队请求 {base}→{target} 超出三挡范围，撤销",
                       {"input_id": event.event_id, "request_id": req.request_id,
                        "from_gear": base, "target_gear": target,
                        "reason": "range_out", "tick": self.tick})
            return

        ok, pred = self.protection_check(target)
        req.predicted_rpm = pred
        if not ok:
            req.status = REQ_CANCELLED
            req.cancel_reason = "clutch_protection_overrev"
            self._emit("request_revoked",
                       f"排队换挡与离合保护同拍：{base}→{target} 预测接合转速 "
                       f"{pred:.0f} rpm 超过红线 {self.cfg.redline_rpm:.0f}，撤销请求",
                       {"input_id": event.event_id, "request_id": req.request_id,
                        "from_gear": base, "target_gear": target,
                        "predicted_rpm": pred, "redline_rpm": self.cfg.redline_rpm,
                        "reason": "clutch_protection_overrev", "tick": self.tick})
            return

        self.queued = req
        self._emit("request_queued",
                   f"离合分离期间保存有效请求 {base}→{target}（绑定输入 {event.event_id}）",
                   {"input_id": event.event_id, "request_id": req.request_id,
                    "from_gear": base, "target_gear": target,
                    "predicted_rpm": pred, "tick": self.tick})

    def _start_or_reject(self, req: ShiftRequest, reason_context: str) -> None:
        if req.target_gear not in GEARS:
            req.status = REQ_CANCELLED
            req.cancel_reason = "range_out"
            self._emit("request_revoked",
                       f"{req.from_gear}→{req.target_gear} 超出 1-3 挡范围，撤销",
                       {"input_id": req.input_id, "request_id": req.request_id,
                        "from_gear": req.from_gear, "target_gear": req.target_gear,
                        "reason": "range_out", "context": reason_context,
                        "tick": self.tick})
            return

        ok, pred = self.protection_check(req.target_gear)
        req.predicted_rpm = pred
        if not ok:
            req.status = REQ_CANCELLED
            req.cancel_reason = "clutch_protection_overrev"
            self._emit("shift_revoked_protection",
                       f"离合保护拦截 {req.from_gear}→{req.target_gear}："
                       f"预测接合转速 {pred:.0f} rpm > 红线 {self.cfg.redline_rpm:.0f}，"
                       f"保留当前 {self.gear} 挡，撤销请求",
                       {"input_id": req.input_id, "request_id": req.request_id,
                        "from_gear": req.from_gear, "target_gear": req.target_gear,
                        "predicted_rpm": pred, "redline_rpm": self.cfg.redline_rpm,
                        "speed_mps": self.v_mps,
                        "reason": "clutch_protection_overrev",
                        "context": reason_context, "tick": self.tick})
            return

        req.status = REQ_ACTIVE
        self.active = req
        self.phase = SHIFTING
        self.shift_ticks_left = self.cfg.shift_ticks
        # 每开启一个新的断扭周期就进入下一离合代次，并把代次绑定到请求
        self.clutch_generation += 1
        req.clutch_generation = self.clutch_generation
        self._emit("shift_started",
                   f"开始换挡 {req.from_gear}→{req.target_gear}（输入 {req.input_id}），"
                   f"离合分离 {self.cfg.shift_ticks} 步，预测接合 {pred:.0f} rpm",
                   {"input_id": req.input_id, "request_id": req.request_id,
                    "from_gear": req.from_gear, "target_gear": req.target_gear,
                    "shift_ticks": self.cfg.shift_ticks,
                    "predicted_rpm": pred, "tick": self.tick,
                    "clutch_generation": req.clutch_generation})

    def _update_clutch_cycle(self) -> None:
        if self.phase != SHIFTING or self.active is None:
            return
        self.shift_ticks_left -= 1
        if self.shift_ticks_left > 0:
            return
        self._complete_active_cycle()

    def _complete_active_cycle(self) -> None:
        req = self.active
        assert req is not None
        ok, pred = self.protection_check(req.target_gear)
        if not ok:
            # 接合同拍保护：速度在断扭窗口内变化导致越线 → 撤销本次接合
            req.status = REQ_CANCELLED
            req.cancel_reason = "clutch_protection_overrev_at_engagement"
            self._emit("shift_revoked_protection",
                       f"接合同拍离合保护触发：{req.from_gear}→{req.target_gear} "
                       f"当前预测 {pred:.0f} rpm 越线，撤销，保持 {self.gear} 挡",
                       {"input_id": req.input_id, "request_id": req.request_id,
                        "target_gear": req.target_gear, "predicted_rpm": pred,
                        "reason": "clutch_protection_overrev_at_engagement",
                        "tick": self.tick})
            self.active = None
            self.phase = ENGAGED
            self.shift_ticks_left = 0
            self._resolve_queued_after_failed_engagement()
            return

        self._engage(req, pred)
        self.active = None
        self.shift_ticks_left = 0

        queued = self.queued
        self.queued = None
        self.queued_extra_presses = 0
        if queued is not None:
            self._settle_queued(queued)
        else:
            self.phase = ENGAGED

    def _resolve_queued_after_failed_engagement(self) -> None:
        """主动请求被保护撤销后，排队请求按实际挡位重新判定去留。"""
        queued = self.queued
        self.queued = None
        self.queued_extra_presses = 0
        if queued is None:
            return
        # 排队目标是相对未完成的 active 目标计算的；若它相对实际挡位仍只跨一挡，
        # 且保护通过，则保留并结算；否则撤销。
        if abs(queued.target_gear - self.gear) == 1 and queued.target_gear in GEARS:
            queued.from_gear = self.gear
            self._settle_queued(queued)
        else:
            queued.status = REQ_CANCELLED
            queued.cancel_reason = "depends_on_cancelled_engagement"
            self._emit("request_revoked",
                       f"主动换挡被撤销，排队请求 {queued.target_gear} 挡不再满足"
                       f"单步相邻约束，一并撤销",
                       {"input_id": queued.input_id, "request_id": queued.request_id,
                        "target_gear": queued.target_gear, "actual_gear": self.gear,
                        "reason": "depends_on_cancelled_engagement", "tick": self.tick})

    def _settle_queued(self, req: ShiftRequest) -> None:
        """把离合分离期间保存的那一个有效请求送入下一个换挡周期。"""
        req.from_gear = self.gear
        if abs(req.target_gear - self.gear) != 1 or req.target_gear not in GEARS:
            req.status = REQ_CANCELLED
            req.cancel_reason = "sequential_constraint"
            self._emit("request_revoked",
                       f"排队请求目标 {req.target_gear} 与实际挡位 {self.gear} "
                       f"不相邻，违反一次接合只跨一挡，撤销",
                       {"input_id": req.input_id, "request_id": req.request_id,
                        "actual_gear": self.gear, "target_gear": req.target_gear,
                        "reason": "sequential_constraint", "tick": self.tick})
            self.phase = ENGAGED
            return
        ok, pred = self.protection_check(req.target_gear)
        req.predicted_rpm = pred
        if not ok:
            req.status = REQ_CANCELLED
            req.cancel_reason = "clutch_protection_overrev"
            self._emit("request_revoked",
                       f"剩余排队输入结算时离合保护拦截 {self.gear}→{req.target_gear}："
                       f"预测 {pred:.0f} rpm 越线，保留 {self.gear} 挡",
                       {"input_id": req.input_id, "request_id": req.request_id,
                        "from_gear": self.gear, "target_gear": req.target_gear,
                        "predicted_rpm": pred,
                        "reason": "clutch_protection_overrev", "tick": self.tick})
            self.phase = ENGAGED
            return
        self._emit("request_retained",
                   f"保留并结算排队请求 {self.gear}→{req.target_gear}（输入 {req.input_id}）",
                   {"input_id": req.input_id, "request_id": req.request_id,
                    "from_gear": self.gear, "target_gear": req.target_gear,
                    "predicted_rpm": pred, "tick": self.tick})
        self._start_or_reject(req, reason_context="queued_settlement")
        # _start_or_reject 成功会把 req 置为 active；若被拒则保持 ENGAGED。

    def _engage(self, req: ShiftRequest, predicted_rpm: float) -> None:
        """完成啮合：实际挡位跨入 req.target，发出对应牵引脉冲。"""
        old_gear = self.gear
        self.gear = req.target_gear
        self.gear_bound_input_id = req.input_id
        self.rpm = predicted_rpm
        req.status = REQ_ENGAGED
        req.engaged_tick = self.tick

        torque = torque_curve_nm(self.rpm, self.throttle)
        total_ratio = TOTAL_RATIOS[self.gear]
        wheel_torque = torque * total_ratio * DRIVELINE_EFFICIENCY
        force = wheel_torque / WHEEL_RADIUS_M
        self.pulse_seq += 1
        pulse = TractionPulse(
            pulse_seq=self.pulse_seq,
            tick=self.tick,
            gear=self.gear,
            request_id=req.request_id,
            input_id=req.input_id,
            speed_mps=self.v_mps,
            reengage_rpm=predicted_rpm,
            throttle=self.throttle,
            engine_torque_nm=torque,
            total_ratio=total_ratio,
            wheel_torque_nm=wheel_torque,
            wheel_force_n=force,
            clutch_generation=req.clutch_generation,
        )
        self.pulses.append(pulse)
        self._emit(
            "gear_engaged",
            f"实际啮合 {old_gear}→{self.gear} 挡（一次接合只跨目标挡），"
            f"接合转速 {predicted_rpm:.1f} rpm（v={self.v_mps:.2f} m/s，"
            f"总齿比 {total_ratio:g}），车轮牵引脉冲 #{self.pulse_seq} "
            f"F={force:.0f} N",
            {"from_gear": old_gear, "gear": self.gear,
             "input_id": req.input_id, "request_id": req.request_id,
             "reengage_rpm": predicted_rpm, "speed_mps": self.v_mps,
             "pulse_seq": self.pulse_seq, "wheel_force_n": force,
             "clutch_generation": req.clutch_generation, "tick": self.tick},
        )

    # ------------------------------------------------------------------ #
    # 物理积分
    # ------------------------------------------------------------------ #
    def _integrate(self) -> float:
        dt = self.cfg.dt_s
        if self.phase == ENGAGED:
            # 接合：转速运动学绑定车速与齿比（低速时怠速托底，模拟离合滑磨）
            kin = kinematic_rpm(self.v_mps, self.gear)
            self.rpm = max(float(self.cfg.idle_rpm), kin)
            torque = torque_curve_nm(self.rpm, self.throttle)
            force_drive = wheel_force_n(torque, self.gear)
        else:
            # 断扭：车轮无牵引脉冲；发动机自由转速追随节气门目标
            target = self.cfg.idle_rpm + self.throttle * (
                self.cfg.redline_rpm - 500.0 - self.cfg.idle_rpm
            )
            rate = 5200.0 * dt  # rpm per step
            if self.rpm < target:
                self.rpm = min(target, self.rpm + rate)
            else:
                self.rpm = max(target, self.rpm - rate)
            force_drive = 0.0

        # 安全兜底：任何情况下转速不得越过红线（保护逻辑是主防线）
        self.rpm = min(self.rpm, self.cfg.redline_rpm)

        if self.cfg.speed_lock_mps is not None:
            self.v_mps = float(self.cfg.speed_lock_mps)
            self.x_m += self.v_mps * dt
            return force_drive

        v = self.v_mps
        if v > 1e-9:
            f_resist = (
                ROLLING_COEFF * VEHICLE_MASS_KG * GRAVITY_MPS2
                + 0.5 * AIR_DENSITY_KGPM3 * AIR_CDA_M2 * v * v
            )
        else:
            f_resist = 0.0
        f_brake = self.brake * BRAKE_FORCE_N

        f_net = force_drive - f_resist - f_brake
        a = f_net / VEHICLE_MASS_KG
        v_new = max(0.0, v + a * dt)
        self.x_m += 0.5 * (v + v_new) * dt
        self.v_mps = v_new
        return force_drive

    def _record_telemetry(self, wheel_force_n: float) -> Telemetry:
        tel = Telemetry(
            tick=self.tick,
            time_s=self.time_s,
            x_m=self.x_m,
            speed_mps=self.v_mps,
            speed_kmh=self.v_mps * 3.6,
            rpm=self.rpm,
            gear=self.gear,
            phase=self.phase,
            throttle=self.throttle,
            brake=self.brake,
            wheel_force_n=wheel_force_n,
            shift_ticks_left=self.shift_ticks_left,
            queued_target=self.queued.target_gear if self.queued else None,
        )
        self.telemetry.append(tel)
        return tel

    # ------------------------------------------------------------------ #
    # 查询辅助
    # ------------------------------------------------------------------ #
    def engagement_log(self) -> List[EngineEvent]:
        return [e for e in self.events if e.kind == "gear_engaged"]

    def revoked_events(self) -> List[EngineEvent]:
        return [e for e in self.events if e.kind.startswith("request_revoked")
                or e.kind == "shift_revoked_protection"]

    def resent_events(self) -> List[EngineEvent]:
        """被识别并忽略的拨片边沿重发事件。"""
        return [e for e in self.events if e.kind == "input_edge_resent"]

    def max_rpm(self) -> float:
        return max((t.rpm for t in self.telemetry), default=self.rpm)

    def gear_sequence(self) -> List[int]:
        """实际啮合挡位序列（含初始挡），按时间去重连续相同值。"""
        seq = [self.scenario.start_gear]
        for e in self.engagement_log():
            g = e.data["gear"]
            if not seq or seq[-1] != g:
                seq.append(g)
        return seq

    def pending_player_inputs(self) -> List[ShiftEvent]:
        """尚未结算的玩家输入：活动请求 + 排队请求对应的输入事件。"""
        ids = []
        if self.active is not None:
            ids.append(self.active.input_id)
        if self.queued is not None:
            ids.append(self.queued.input_id)
        return [ev for i in ids if (ev := self.input_log.get(i)) is not None]

    # ------------------------------------------------------------------ #
    # 序列化 / 恢复
    # ------------------------------------------------------------------ #
    def to_dict(self) -> Dict[str, Any]:
        return {
            "format": "shiftbox-engine/1",
            "tick": self.tick,
            "time_s": self.time_s,
            "x_m": self.x_m,
            "v_mps": self.v_mps,
            "rpm": self.rpm,
            "throttle": self.throttle,
            "brake": self.brake,
            "gear": self.gear,
            "phase": self.phase,
            "shift_ticks_left": self.shift_ticks_left,
            "active": self.active.to_dict() if self.active else None,
            "queued": self.queued.to_dict() if self.queued else None,
            "queued_extra_presses": self.queued_extra_presses,
            "gear_bound_input_id": self.gear_bound_input_id,
            "clutch_generation": self.clutch_generation,
            "resent_edge_count": self.resent_edge_count,
            "request_seq": self.request_seq,
            "pulse_seq": self.pulse_seq,
            "event_seq": self.event_seq,
            "finished": self.finished,
            "finish_tick": self.finish_tick,
            "config": {
                "dt_s": self.cfg.dt_s,
                "shift_ticks": self.cfg.shift_ticks,
                "redline_rpm": self.cfg.redline_rpm,
                "idle_rpm": self.cfg.idle_rpm,
                "speed_lock_mps": self.cfg.speed_lock_mps,
                "start_gear": self.cfg.start_gear,
                "scenario_id": self.cfg.scenario.scenario_id,
            },
            "input_log": self.input_log.to_dict(),
            "script": [s.to_dict() for s in self.script],
            "events": [e.to_dict() for e in self.events],
            "pulses": [p.to_dict() for p in self.pulses],
            "telemetry": [asdict(t) for t in self.telemetry],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ShiftboxEngine":
        cfg_data = data.get("config", {})
        scenario = SCENARIOS.get(cfg_data.get("scenario_id", PRACTICE_SCENARIO.scenario_id),
                                 PRACTICE_SCENARIO)
        cfg = EngineConfig(
            dt_s=float(cfg_data.get("dt_s", 1 / 60)),
            shift_ticks=int(cfg_data.get("shift_ticks", SHIFT_TICKS)),
            redline_rpm=float(cfg_data.get("redline_rpm", REDLINE_RPM)),
            idle_rpm=float(cfg_data.get("idle_rpm", IDLE_RPM)),
            speed_lock_mps=cfg_data.get("speed_lock_mps"),
            start_gear=cfg_data.get("start_gear"),
            scenario=scenario,
        )
        engine = cls.__new__(cls)
        engine.cfg = cfg
        engine.scenario = scenario
        engine.tick = int(data["tick"])
        engine.time_s = float(data["time_s"])
        engine.x_m = float(data["x_m"])
        engine.v_mps = float(data["v_mps"])
        engine.rpm = float(data["rpm"])
        engine.throttle = float(data["throttle"])
        engine.brake = float(data["brake"])
        engine.gear = int(data["gear"])
        engine.phase = data["phase"]
        engine.shift_ticks_left = int(data["shift_ticks_left"])
        engine.active = ShiftRequest.from_dict(data["active"]) if data.get("active") else None
        engine.queued = ShiftRequest.from_dict(data["queued"]) if data.get("queued") else None
        engine.queued_extra_presses = int(data.get("queued_extra_presses", 0))
        engine.gear_bound_input_id = data.get("gear_bound_input_id")
        engine.clutch_generation = int(data.get("clutch_generation", 0))
        engine.resent_edge_count = int(data.get("resent_edge_count", 0))
        engine.request_seq = int(data.get("request_seq", 0))
        engine.pulse_seq = int(data.get("pulse_seq", 0))
        engine.event_seq = int(data.get("event_seq", 0))
        engine.finished = bool(data.get("finished", False))
        engine.finish_tick = data.get("finish_tick")
        engine.input_log = InputLog.from_dict(data.get("input_log", {}))
        engine.script = [StepInput.from_dict(s) for s in data.get("script", [])]
        engine.events = [EngineEvent(**e) for e in data.get("events", [])]
        engine.pulses = [TractionPulse(**p) for p in data.get("pulses", [])]
        engine.telemetry = [Telemetry(**t) for t in data.get("telemetry", [])]
        return engine

    def clone_for_replay(self) -> "ShiftboxEngine":
        """用当前配置新建一台同场景引擎（用于从脚本重放比对）。"""
        return ShiftboxEngine(EngineConfig(
            dt_s=self.cfg.dt_s,
            shift_ticks=self.cfg.shift_ticks,
            redline_rpm=self.cfg.redline_rpm,
            idle_rpm=self.cfg.idle_rpm,
            speed_lock_mps=self.cfg.speed_lock_mps,
            start_gear=self.cfg.start_gear,
            scenario=self.cfg.scenario,
        ))
