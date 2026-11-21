"""创建历史日志并导出完整差异。"""

from __future__ import annotations

import csv
import datetime as dt
import os
import re
from pathlib import Path
from typing import TextIO

LOG_DIR = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "rsync-gui" / "logs"


def open_history_log(task_name: str) -> tuple[TextIO, Path]:
    """! @brief 创建权限受限的任务日志，调用方负责关闭文件。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    basename = re.sub(r"[^A-Za-z0-9_-]", "_", task_name)[:32] or "task"
    path = LOG_DIR / f"{now}_{basename}.log"
    # 日志可能包含服务器和路径信息，创建时即限制为当前用户访问。
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8"), path


def write_diff_csv(path: str, rows: list[dict], checked_rows: set[int]) -> None:
    """! @brief 导出完整预览和勾选状态，保留电子表格的文件名转义。"""
    with open(path, "w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["已勾选", "操作", "大小(B)", "相对路径", "rsync标识"])
        for idx, rec in enumerate(rows):
            # Avoid spreadsheet formula execution when a filename begins with =, +, -, @.
            name = rec["path"]
            if name.lstrip()[:1] in ("=", "+", "-", "@"):
                name = "'" + name
            writer.writerow(
                [
                    "是" if idx in checked_rows else "否",
                    rec["status"],
                    rec["bytes"],
                    name,
                    rec["code"],
                ]
            )
