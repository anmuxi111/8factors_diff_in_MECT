"""Load workstation-specific settings from an untracked file."""
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE / "本地配置.json"


def read_config(path=None):
    if path is None:
        path = DEFAULT_CONFIG
        if not path.is_file():
            return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("本地配置必须是 JSON 对象")
    return value


def info_key(root, info):
    return info.resolve().relative_to(root.resolve()).as_posix()


def choose_path(argument, config, key, option):
    if argument is None and not config.get(key):
        raise ValueError(f"请指定 {option} 或设置本地配置项 {key}")
    return Path(argument if argument is not None else config[key]).resolve()
