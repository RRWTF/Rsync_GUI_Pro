"""解析 rsync 差异，并确定可安全单独同步的路径。"""

from __future__ import annotations

import re

MARKER = "@@RSYNC_GUI_DIFF@@"
STATUS_ALL = ("全部", "新增", "更新", "删除", "目录", "属性", "其他")


def parse_diff(line: str) -> dict | None:
    if not line.startswith(MARKER + "|"):
        return None
    parts = line.split("|", 3)
    if len(parts) != 4:
        return None
    _, code, size, path = parts
    # Rsync escapes control bytes as backslash-hash-octal in --out-format.
    path = re.sub(r"\\#([0-7]{3})", lambda m: chr(int(m.group(1), 8)), path)
    if not code or not path:
        return None
    if code.startswith("*deleting"):
        status = "删除"
    elif len(code) >= 2 and code[1] == "d":
        status = "目录"
    elif "+++++++++" in code:
        status = "新增"
    elif code[0] in (">", "<"):
        status = "更新"
    elif code[0] == ".":
        status = "属性"
    else:
        status = "其他"
    try:
        n = int(size)
    except ValueError:
        n = 0
    return {"status": status, "path": path, "bytes": n, "code": code.strip()}


def selected_file_path(row: dict) -> str | None:
    """Return a safe relative file path; intentionally reject directory rows.

    The rsync preview uses %n (not %n%L), so symlinks retain their real
    path rather than the printable ' -> target' suffix.
    """
    if row.get("status") == "目录":
        return None
    path = row.get("path", "")
    if not isinstance(path, str) or not path or path.endswith("/"):
        return None
    # Reject special / ambiguous source names and un-decodable source bytes.
    if (
        "\x00" in path
        or "\ufffd" in path
        or any(ord(c) < 32 for c in path)
        or path.startswith("/")
        or "\\" in path
        or path in (".", "..")
    ):
        return None
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return path


def bytes_label(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        n /= 1024
        if n < 1024:
            return f"{n:.1f} {unit}"
    return f"{n:.1f} EB"
