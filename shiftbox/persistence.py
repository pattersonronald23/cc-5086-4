"""顺序换挡的保存与恢复（JSON，确定性，无外部依赖）。

存档包含引擎完整快照（挡位、离合状态、活动/排队请求、输入台账、
脚本、事件与脉冲日志）。恢复后既可直接接续，也可用存档中的原始
输入脚本重放，核对“实际啮合挡位绑定的仍是原先的输入”。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Union

from .engine import ShiftboxEngine

SAVE_FORMAT = "shiftbox-save/1"


@dataclass
class LoadedGame:
    engine: ShiftboxEngine
    envelope: Dict[str, Any]

    @property
    def format(self) -> str:
        return str(self.envelope.get("format", ""))


def save_game(path: Union[str, Path], engine: ShiftboxEngine,
              extra: Optional[Dict[str, Any]] = None) -> Path:
    """把引擎当前局面原子写入 JSON 存档。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    envelope = {
        "format": SAVE_FORMAT,
        "engine": engine.to_dict(),
        "extra": extra or {},
    }
    data = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp",
                                    prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def load_game(path: Union[str, Path]) -> LoadedGame:
    """读取存档并重建引擎（不推进任何物理步）。"""
    path = Path(path)
    with path.open("r", encoding="utf-8") as fh:
        envelope = json.load(fh)
    if envelope.get("format") != SAVE_FORMAT:
        raise ValueError(f"无法识别的存档格式: {envelope.get('format')!r}")
    engine_data = envelope.get("engine")
    if not isinstance(engine_data, dict):
        raise ValueError("存档缺少 engine 快照")
    engine = ShiftboxEngine.from_dict(engine_data)
    return LoadedGame(engine=engine, envelope=envelope)


def replay_saved_script(path: Union[str, Path]) -> ShiftboxEngine:
    """载入存档中的原始输入脚本，从同场景初始局面完整重放。"""
    loaded = load_game(path)
    engine = loaded.engine.clone_for_replay()
    engine.run_script(loaded.engine.script)
    return engine
