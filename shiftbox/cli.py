"""顺序换挡项目的无头入口：

    python -m shiftbox.cli practice [--scenario KEY] [--json]
    python -m shiftbox.cli verify
    python -m shiftbox.cli save-sample PATH
    python -m shiftbox.cli replay-save PATH
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from .practice import (
    DERIVED_EXPECTED,
    LITERAL_ANCHORS,
    PRACTICE_KEYS,
    all_practice_runs,
    engagement_locations,
    max_gear_divergence,
    run_named,
)
from .persistence import save_game, load_game, replay_saved_script
from .script import ShiftEvent, StepInput, UP
from . import __version__


def _summary(engine) -> Dict[str, Any]:
    return {
        "tick": engine.tick,
        "x_m": round(engine.x_m, 3),
        "speed_kmh": round(engine.v_mps * 3.6, 2),
        "gear": engine.gear,
        "phase": engine.phase,
        "gear_sequence": engine.gear_sequence(),
        "bound_input": engine.gear_bound_input_id,
        "max_rpm": round(engine.max_rpm(), 2),
        "pulses": [
            {"tick": p.tick, "gear": p.gear, "input_id": p.input_id,
             "reengage_rpm": round(p.reengage_rpm, 4),
             "wheel_force_n": round(p.wheel_force_n, 2)}
            for p in engine.pulses
        ],
        "revoked": [
            {"tick": e.tick, "kind": e.kind, "message": e.message}
            for e in engine.revoked_events()
        ],
        "events": [
            {"tick": e.tick, "kind": e.kind, "message": e.message}
            for e in engine.events
            if e.kind in ("shift_started", "gear_engaged", "request_queued",
                          "request_coalesced", "request_retained",
                          "request_revoked", "shift_revoked_protection")
        ],
    }


def _print_human(key: str, run) -> None:
    e = run.engine
    print(f"\n=== 练习场景: {key} ===")
    print(f"结束 tick={e.tick}  距离={e.x_m:.2f} m  车速={e.v_mps * 3.6:.1f} km/h"
          f"  实际挡位={e.gear}  绑定输入={e.gear_bound_input_id}")
    print(f"实际啮合挡位序列: {e.gear_sequence()}")
    print(f"发动机最高转速: {e.max_rpm():.1f} rpm（红线 {e.cfg.redline_rpm:.0f}）")
    print("换挡/脉冲事件:")
    for ev in e.events:
        if ev.kind in ("shift_started", "gear_engaged", "request_queued",
                       "request_coalesced", "request_retained",
                       "request_revoked", "shift_revoked_protection"):
            print(f"  [t={ev.tick:4d}] {ev.kind:28s} {ev.message}")
    print("车轮牵引脉冲:")
    for p in e.pulses:
        print(f"  #{p.pulse_seq} t={p.tick} 啮合 {p.gear} 挡 "
              f"转速 {p.reengage_rpm:8.2f} rpm  车轮力 {p.wheel_force_n:9.2f} N"
              f"  输入 {p.input_id}")


def cmd_practice(args) -> int:
    if args.scenario == "all":
        runs = all_practice_runs()
        payload: Dict[str, Any] = {"version": __version__, "scenarios": {}}
        for key, run in runs.items():
            payload["scenarios"][key] = _summary(run.engine)
            if not args.json:
                _print_human(key, run)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    run = run_named(args.scenario)
    if args.json:
        print(json.dumps({"scenario": args.scenario, "summary": _summary(run.engine)},
                         ensure_ascii=False, indent=2))
    else:
        _print_human(args.scenario, run)
    return 0


def cmd_verify(args) -> int:
    """运行与回归用例相同的关键不变量自检（不依赖 unittest/pytest）。"""
    failures: List[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))
        if not cond:
            failures.append(name)

    runs = all_practice_runs()
    canon = runs["canonical"].engine
    check("canonical 最终三挡", canon.gear == 3 and canon.gear_sequence() == [1, 2, 3])
    check("canonical 啮合刻度 88/158",
          [p.tick for p in canon.pulses] == [88, 158],
          str([p.tick for p in canon.pulses]))
    check("canonical 绑定原始输入",
          [p.input_id for p in canon.pulses] == ["practice-up-1", "practice-up-2"])

    burst = runs["lift_burst"].engine
    check("同步松油三连点 -> 实际啮合 [2,3]",
          [p.gear for p in burst.pulses] == [2, 3], str([p.gear for p in burst.pulses]))
    check("同步爆发仅保存一个排队请求且第三次合并",
          any(e.kind == "request_coalesced" and e.data.get("extra_presses") == 1
              for e in burst.events))
    check("断扭窗口内牵引力为零",
          all(t.wheel_force_n == 0.0 for t in burst.telemetry if t.phase == "shifting"))

    dbl = runs["double_tap"].engine
    eng_ticks = [(e.data.get("from_gear"), e.data.get("gear"), e.tick)
                 for e in dbl.engagement_log()]
    check("断扭双按：两次接合分别只跨一挡",
          eng_ticks == [(1, 2, 48), (2, 3, 66)], str(eng_ticks))
    check("断扭双按：第二次点按被合并",
          any(e.kind == "request_coalesced" for e in dbl.events))

    pr = runs["pause_resume"].engine
    check("暂停恢复：重发边沿被忽略且不多升挡",
          pr.gear == 3 and len(pr.resent_events()) == 1
          and all(p.input_id != "resume-up" or p.clutch_generation != 2
                  for p in pr.pulses),
          f"gear={pr.gear} resent={len(pr.resent_events())}")
    check("暂停恢复：真实第二次按压才升入三挡并绑定",
          pr.gear_bound_input_id == "resume-up-next"
          and [(p.gear, p.input_id) for p in pr.pulses] == [
              (2, "resume-up"), (3, "resume-up-next")],
          str([(p.gear, p.input_id) for p in pr.pulses]))
    check("暂停恢复：重发不产生新离合代次",
          [p.clutch_generation for p in pr.pulses] == [1, 2],
          str([p.clutch_generation for p in pr.pulses]))

    l20 = runs["locked_rpm_20"].engine
    check("锁速20 二挡接合转速=4456.3384",
          abs(l20.pulses[0].reengage_rpm - LITERAL_ANCHORS["locked_20_gear2_rpm"]) < 1e-3,
          str(l20.pulses[0].reengage_rpm))
    check("锁速20 三挡接合转速=3119.4369",
          abs(l20.pulses[1].reengage_rpm - LITERAL_ANCHORS["locked_20_gear3_rpm"]) < 1e-3)
    check("平台扭矩脉冲力 二挡=4078.67N",
          abs(l20.pulses[0].wheel_force_n - LITERAL_ANCHORS["plateau_force_gear2_n"]) < 1e-3,
          str(l20.pulses[0].wheel_force_n))

    prot = runs["protection_22"].engine
    check("保护撤销 2->1（7353>7000）",
          prot.gear == 2 and len(prot.pulses) == 0
          and any(e.kind == "shift_revoked_protection" for e in prot.events))
    check("重放全程发动机不过转", prot.max_rpm() <= DERIVED_EXPECTED["redline_rpm"] + 1e-9,
          f"max={prot.max_rpm():.2f}")

    print(f"\n推导期望值锚点: {json.dumps(LITERAL_ANCHORS, ensure_ascii=False)}")
    if failures:
        print(f"\n{len(failures)} 项自检失败: {failures}", file=sys.stderr)
        return 1
    print("\n全部练习场景不变量自检通过。")
    return 0


def cmd_save_sample(args) -> int:
    run = run_named("lift_burst")
    path = save_game(args.path, run.engine, extra={"sample": "lift_burst"})
    print(f"已保存示例存档: {path}")
    return 0


def cmd_replay_save(args) -> int:
    loaded = load_game(args.path)
    e = loaded.engine
    print(f"载入存档: {args.path}")
    print(f"  tick={e.tick} 挡位={e.gear} 绑定输入={e.gear_bound_input_id}")
    print(f"  输入台账事件数={len(e.input_log.events_by_id)} 脚本步数={len(e.script)}")
    rep = replay_saved_script(args.path)
    ok = rep.gear == e.gear and rep.gear_bound_input_id == e.gear_bound_input_id
    print(f"  原始脚本重放: 挡位={rep.gear} 绑定={rep.gear_bound_input_id} "
          f"脉冲={[(p.gear, p.input_id) for p in rep.pulses]}")
    print("绑定核对:", "一致" if ok else "不一致")
    return 0 if ok else 1


def cmd_track_gear_map(args) -> int:
    """沿赛道逐拍核查实际啮合挡位，并用同一输入对照重发轨迹的最大分歧。"""
    from .engine import ShiftboxEngine
    from .practice import prepare_named

    cfg, script = prepare_named(args.scenario)
    engine = ShiftboxEngine(cfg)
    engine.run_script(script)

    print(f"=== 赛道啮合图：{args.scenario}（{engine.scenario.title}）===")
    print(f"最终 tick={engine.tick} 实际挡位={engine.gear} "
          f"绑定={engine.gear_bound_input_id} 离合代次={engine.clutch_generation} "
          f"忽略重发={engine.resent_edge_count} 次")
    print("实际啮合挡位序列:", engine.gear_sequence())
    print("沿赛道的每次实际啮合：")
    for loc in engagement_locations(engine):
        step = loc["gear"] - loc["from_gear"]
        flag = "OK" if abs(step) == 1 else "违反一次接合只跨一挡"
        print(f"  t={loc['tick']:4d} x={loc['x_m']:7.2f}m "
              f"{loc['from_gear']}->{loc['gear']} 挡 "
              f"代次={loc['clutch_generation']} 输入={loc['input_id']} [{flag}]")

    # 同一条驾驶输入：用全新同场景引擎完整重放存档中的原始脚本，
    # 逐拍对照实际啮合挡位（重放路径会再次遇到同一拨片边沿 id）。
    replay = engine.clone_for_replay()
    replay.run_script(engine.script)
    divergence = max_gear_divergence(engine, replay)
    print("同输入重放对照：实际啮合挡位最大分歧 =",
          f"{divergence['max_abs_diff']} 挡 @ t={divergence['tick']} "
          f"x={divergence['x_m']}m（基准 {divergence['gear_a']} vs "
          f"重放 {divergence['gear_b']}）")

    # 暂停恢复路径：在终点局面存档恢复，重发“当前挡位实际绑定的那条已消费
    # 边沿”。它必须被识别为重发并忽略，恢复后挡位与基准完全一致。
    import tempfile
    from pathlib import Path
    bound_id = engine.gear_bound_input_id
    with tempfile.TemporaryDirectory() as td:
        save_path = Path(td) / "pause.json"
        save_game(save_path, engine)
        restored = load_game(save_path).engine
    if bound_id is not None:
        restored.step(StepInput(throttle=0.0, shifts=[
            ShiftEvent(UP, event_id=bound_id, source="replay")]))
        for _ in range(18):
            restored.step_once()
    resume_divergence = max_gear_divergence(engine, restored)
    print("暂停恢复重发对照：重发绑定边沿", bound_id,
          f"-> 实际啮合挡位最大分歧 {resume_divergence['max_abs_diff']} 挡"
          f"（基准 {engine.gear} 挡 vs 恢复后 {restored.gear} 挡），"
          f"忽略重发 {restored.resent_edge_count} 次")

    if divergence["max_abs_diff"] != 0 or resume_divergence["max_abs_diff"] != 0:
        print("重放/恢复引入了额外换挡，重发边沿去重失效。", file=sys.stderr)
        return 1
    print("两条路径逐拍挡位一致：重发边沿未造成多升挡。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shiftbox",
        description="顺序换挡项目：连续三挡短直道仿真 / 练习 / 回归校验")
    sub = parser.add_subparsers(dest="command", required=True)

    p_practice = sub.add_parser("practice", help="运行练习场景脚本")
    p_practice.add_argument("--scenario", default="all",
                            choices=["all", *PRACTICE_KEYS])
    p_practice.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    p_practice.set_defaults(func=cmd_practice)

    p_verify = sub.add_parser("verify", help="运行关键不变量自检")
    p_verify.set_defaults(func=cmd_verify)

    p_map = sub.add_parser("track-gear-map",
                           help="沿赛道核查实际啮合挡位与重放最大分歧")
    p_map.add_argument("--scenario", default="pause_resume",
                       choices=list(PRACTICE_KEYS))
    p_map.set_defaults(func=cmd_track_gear_map)

    p_save = sub.add_parser("save-sample", help="把松油连点场景存为 JSON 存档")
    p_save.add_argument("path")
    p_save.set_defaults(func=cmd_save_sample)

    p_replay = sub.add_parser("replay-save", help="载入存档并用原始输入重放核对绑定")
    p_replay.add_argument("path")
    p_replay.set_defaults(func=cmd_replay_save)
    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
