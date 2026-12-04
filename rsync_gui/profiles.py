"""任务配置的默认值、兼容迁移和读写。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "rsync-gui"
PROFILES_FILE = APP_DIR / "profiles.json"
OLD_CONFIG_FILE = APP_DIR / "config.json"

DEFAULT_EXCLUDES = "\n".join(
    [
        ".git/",
        "*.logs",
        ".vscode/",
        ".codex/",
        "build/",
        "devel/",
        "install/",
        "logs/",
        "log/",
        ".venv/",
        ".agents/",
        "__pycache__/",
        "*.egg-info/",
        "rsync_*",
    ]
)
DEFAULT_PROFILE = {
    "direction": "upload",
    "host": "",
    "user": "",
    "port": "22",
    "key_file": "",
    "jump_host": "",
    "local_dir": "",
    "remote_dir": "",
    "dest_host": "",
    "dest_user": "",
    "dest_port": "",
    "dest_dir": "",
    "dest_key_file": "",
    "dest_jump_host": "",
    "remote_reverse": False,
    "remote_route": "bridge",
    "use_delete": False,
    "compare_mode": "quick",
    "excludes": DEFAULT_EXCLUDES,
}
COMPARE_LABELS = {
    "quick": "快速（大小+时间）",
    "checksum": "精确（Checksum）",
}
COMPARE_VALUES = {label: mode for mode, label in COMPARE_LABELS.items()}


def get_patterns(value: str) -> list[str]:
    return [s.strip() for s in value.splitlines() if s.strip() and not s.lstrip().startswith("#")]


def sanitized_profile(data: object) -> dict:
    result = DEFAULT_PROFILE.copy()
    if isinstance(data, dict):
        for key, default in DEFAULT_PROFILE.items():
            value = data.get(key, default)
            if isinstance(default, bool):
                result[key] = value if isinstance(value, bool) else default
            elif isinstance(value, str):
                result[key] = value
    if result["direction"] not in ("upload", "download", "remote"):
        result["direction"] = "upload"
    if result["compare_mode"] not in COMPARE_LABELS:
        result["compare_mode"] = "quick"
    if result["remote_route"] not in ("bridge", "direct"):
        result["remote_route"] = "bridge"
    return result


def remote_endpoints(p: dict) -> tuple[dict, dict]:
    """! @brief 按本次方向返回两端连接，保留任务中 A、B 的固定身份。"""
    source = {**p, "direction": "upload"}
    target = {**p, "direction": "upload"}
    for field in ("host", "user", "port", "key_file", "jump_host"):
        target[field] = p["dest_" + field]
    target["remote_dir"] = p["dest_dir"]
    return (target, source) if p["remote_reverse"] else (source, target)


def load_profiles() -> tuple[dict[str, dict], str, bool]:
    """Returns profiles, active name, legacy-migration flag."""
    if PROFILES_FILE.exists():
        try:
            data = json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
            entries = data.get("profiles", {})
            if not isinstance(entries, dict) or not entries:
                raise ValueError("任务列表为空")
            profiles = {
                str(name): sanitized_profile(p)
                for name, p in entries.items()
                if isinstance(name, str) and name and isinstance(p, dict)
            }
            if not profiles:
                raise ValueError("没有有效的任务")
            active = data.get("active", "")
            return profiles, active if active in profiles else next(iter(profiles)), False
        except (OSError, ValueError, TypeError) as e:
            raise ValueError(f"无法读取 {PROFILES_FILE}：{e}") from e
    if OLD_CONFIG_FILE.exists():
        try:
            data = json.loads(OLD_CONFIG_FILE.read_text(encoding="utf-8"))
            return {"从旧版导入": sanitized_profile(data)}, "从旧版导入", True
        except (OSError, ValueError, TypeError):
            pass
    return {"默认任务": DEFAULT_PROFILE.copy()}, "默认任务", False


def persist_profiles(profiles: dict[str, dict], active: str) -> None:
    """Atomically save non-secret configuration with mode 0600."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    data = {"schema": 2, "active": active, "profiles": profiles}
    fd, filename = tempfile.mkstemp(prefix=".profiles-", suffix=".tmp", dir=APP_DIR)
    target_tmp = Path(filename)
    try:
        os.chmod(target_tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(target_tmp, PROFILES_FILE)
    finally:
        try:
            target_tmp.unlink(missing_ok=True)
        except OSError:
            pass
