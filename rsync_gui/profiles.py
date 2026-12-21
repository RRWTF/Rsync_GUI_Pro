"""任务配置的默认值、兼容迁移和读写。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

APP_DIR = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "rsync-gui"
PROFILES_FILE = APP_DIR / "profiles.json"
OLD_CONFIG_FILE = APP_DIR / "config.json"
UI_FILE = APP_DIR / "ui.json"
NAVIGATION_MODES = ("树形目录", "紧凑目录")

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
        ".ruff_cache/",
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
    "omit_dir_times": True,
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
    if isinstance(data, dict) and "endpoints" in data:
        return task_profile(data)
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


CONNECTION_FIELDS = ("host", "user", "port", "key_file", "jump_host")
ENDPOINT_FIELDS = ("id", "name", "kind", "directory", *CONNECTION_FIELDS)
TASK_OPTIONS = ("remote_route", "use_delete", "omit_dir_times", "compare_mode", "excludes")


def task_profile(data: dict) -> dict:
    """! @brief 读取多端点任务，或把旧任务的连接和方向迁移成固定端点 ID。"""
    options = sanitized_profile({key: data[key] for key in TASK_OPTIONS if key in data})
    if "endpoints" not in data:
        legacy = sanitized_profile(data)
        endpoints = [{"id": "local", "name": "本机", "kind": "local", "directory": legacy["local_dir"]}]
        for endpoint_id, name, prefix, directory in (
            ("remote-a", "远程 A", "", "remote_dir"),
            ("remote-b", "远程 B", "dest_", "dest_dir"),
        ):
            has_connection = any(legacy[prefix + field] for field in CONNECTION_FIELDS)
            if prefix and legacy["direction"] != "remote" and not has_connection and not legacy[directory]:
                continue
            endpoint = {"id": endpoint_id, "name": name, "kind": "ssh", "directory": legacy[directory]}
            endpoint.update({field: legacy[prefix + field] for field in CONNECTION_FIELDS})
            endpoints.append(endpoint)
        source, target = "local", "remote-a"
        if legacy["direction"] == "download":
            source, target = "remote-a", "local"
        elif legacy["direction"] == "remote":
            source, target = ("remote-b", "remote-a") if legacy["remote_reverse"] else ("remote-a", "remote-b")
        return task_profile({**options, "endpoints": endpoints, "source_id": source, "target_id": target})
    entries = data["endpoints"]
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError("每个任务需要本机和至少一个远程端点。")
    endpoints, ids, names = [], set(), set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("端点配置格式错误。")
        endpoint = {key: entry.get(key, "") for key in ENDPOINT_FIELDS}
        if not all(isinstance(value, str) for value in endpoint.values()):
            raise ValueError("端点配置字段必须是文本。")
        if not endpoint["id"] or endpoint["id"] in ids:
            raise ValueError("端点 ID 为空或重复。")
        endpoint["name"] = endpoint["name"].strip()
        if (not endpoint["name"] or len(endpoint["name"]) > 80
                or any(ord(char) < 32 for char in endpoint["name"]) or endpoint["name"] in names):
            raise ValueError("端点名称应为 1～80 个字符，且不重复、不含控制字符。")
        if endpoint["kind"] not in ("local", "ssh"):
            raise ValueError("端点类型必须是本机或 SSH。")
        ids.add(endpoint["id"])
        names.add(endpoint["name"])
        endpoints.append(endpoint)
    if sum(endpoint["kind"] == "local" for endpoint in endpoints) != 1:
        raise ValueError("任务中必须有且仅有一个本机端点。")
    source, target = data.get("source_id"), data.get("target_id")
    if (not isinstance(source, str) or not isinstance(target, str)
            or source not in ids or target not in ids or source == target):
        raise ValueError("请选择两个不同且存在的源端和目标端。")
    targets = data.get("target_ids", [target])
    if (not isinstance(targets, list) or not targets or targets[0] != target
            or any(not isinstance(k, str) or k not in ids or k == source for k in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError("目标列表无效，请选择不同于源端的目标。")
    return {
        **{key: options[key] for key in TASK_OPTIONS},
        "endpoints": endpoints,
        "source_id": source,
        "target_id": target,
        "target_ids": list(targets),
    }


def transfer_profile(data: dict, target_id: str | None = None) -> dict:
    """! @brief 把选中的端点转换为现有执行链路的参数，供命令构建和后台执行共用。"""
    if not isinstance(data, dict) or "endpoints" not in data:
        return sanitized_profile(data)
    task = task_profile(data)
    endpoints = {endpoint["id"]: endpoint for endpoint in task["endpoints"]}
    if target_id is None:
        target_id = task["target_id"]
    if target_id not in task["target_ids"]:
        raise ValueError("目标未选中。")
    source, target = endpoints[task["source_id"]], endpoints[target_id]
    result = {**DEFAULT_PROFILE, **{key: task[key] for key in TASK_OPTIONS}}
    if source["kind"] == "local":
        result.update(direction="upload", local_dir=source["directory"], remote_dir=target["directory"])
        remote = target
    elif target["kind"] == "local":
        result.update(direction="download", local_dir=target["directory"], remote_dir=source["directory"])
        remote = source
    else:
        result.update(direction="remote", remote_dir=source["directory"], dest_dir=target["directory"])
        remote = source
        result.update({"dest_" + field: target[field] for field in CONNECTION_FIELDS})
    result.update({field: remote[field] for field in CONNECTION_FIELDS})
    return result


def remote_endpoints(p: dict) -> tuple[dict, dict]:
    """! @brief 按本次方向返回两端连接，保留任务中 A、B 的固定身份。"""
    source = {**p, "direction": "upload"}
    target = {**p, "direction": "upload"}
    for field in CONNECTION_FIELDS:
        target[field] = p["dest_" + field]
    target["remote_dir"] = p["dest_dir"]
    return (target, source) if p["remote_reverse"] else (source, target)


def export_task(path: Path, name: str, task: dict) -> None:
    if path.resolve() in {p.resolve() for p in (PROFILES_FILE, OLD_CONFIG_FILE, UI_FILE)}:
        raise ValueError("请选择任务配置目录以外的导出文件。")
    _persist_config(path, {"format": "rsync-gui-task-v1", "name": name, "task": task_profile(task)})


def read_task(path: Path) -> tuple[str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != "rsync-gui-task-v1":
        raise ValueError("请选择由“导出任务”生成的 JSON 文件。")
    name, task = data.get("name"), data.get("task")
    if (not isinstance(name, str) or not name.strip() or len(name) > 80
            or any(c in "/\\" or not c.isprintable() for c in name)):
        raise ValueError("任务名称无效。")
    if not isinstance(task, dict) or "endpoints" not in task:
        raise ValueError("缺少任务端点。")
    clean = task_profile(task)
    if any(type(task.get(k)) is not type(clean[k]) or task[k] != clean[k] for k in TASK_OPTIONS):
        raise ValueError("任务选项缺失或无效。")
    return name.strip(), clean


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
    # 白名单清洗端点字段，避免临时密码进入持久化配置。
    data = {
        "schema": 3,
        "active": active,
        "profiles": {name: sanitized_profile(profile) for name, profile in profiles.items()},
    }
    _persist_config(PROFILES_FILE, data)


def load_navigation_mode() -> str:
    """! @brief 恢复应用级目录类别，跨任务沿用用户上次选择。"""
    if not UI_FILE.exists():
        return NAVIGATION_MODES[0]
    try:
        data = json.loads(UI_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取 {UI_FILE}：{exc}") from exc
    mode = data.get("navigation_mode") if isinstance(data, dict) else None
    return mode if mode in NAVIGATION_MODES else NAVIGATION_MODES[0]


def persist_navigation_mode(mode: str) -> None:
    """! @brief 立即保存用户选择，避免界面偏好依赖任务的保存时机。"""
    if mode not in NAVIGATION_MODES:
        raise ValueError("不支持的目录类别。")
    _persist_config(UI_FILE, {"navigation_mode": mode})


def _persist_config(target: Path, data: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=f".{target.stem}-", suffix=".tmp", dir=target.parent)
    target_tmp = Path(filename)
    try:
        os.chmod(target_tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(target_tmp, target)
    finally:
        try:
            target_tmp.unlink(missing_ok=True)
        except OSError:
            pass
