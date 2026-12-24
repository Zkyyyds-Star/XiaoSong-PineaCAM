"""只加载所选场景。密钥不进入配置文件。"""

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "config" / "home.json"


def load(path=None):
    file = Path(path or DEFAULT).expanduser().resolve()
    cfg = json.loads(file.read_text(encoding="utf-8-sig"))
    ids = [r["id"] for r in cfg["members"]]
    if (
        not ids
        or len(ids) != len(set(ids))
        or not all(re.fullmatch("[a-zA-Z0-9_-]{1,48}", i) for i in [cfg["scene"], *ids])
    ):
        raise ValueError("场景和成员编号应唯一，只能用字母、数字、下划线和短横线")
    base = os.environ.get("XIAOSONG_DATA_DIR") or cfg.get("data_dir", "../.local/data")
    cfg["data_dir"] = str((file.parent / base).resolve())
    for key in ("vision", "audio", "cloud", "weather"):
        cfg.setdefault(key, {})
    return cfg


def load_active(path=None):
    """正式入口合并本场景的本机姓名。模拟器与离线工具只读基础配置。"""
    from .member_names import apply_saved

    return apply_saved(load(path))
