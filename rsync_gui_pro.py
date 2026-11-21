#!/usr/bin/env python3
"""Rsync GUI Pro — Linux/Tkinter SSH file sync with named profiles & diff preview.

No third-party Python packages. Requires: python3-tk, rsync, openssh-client.
Optional for SSH password authentication: sshpass.
"""

from rsync_gui.app import SyncApp

# 保留原脚本中可导入的函数，供已有 Python 调用方继续使用。
from rsync_gui.commands import (
    build_remote_mkdir,
    build_rsync,
    build_selective_rsync,
    make_selection_jobs,
    validate_profile,
)
from rsync_gui.diff import (
    MARKER,
    STATUS_ALL,
    bytes_label,
    parse_diff,
    selected_file_path,
)
from rsync_gui.profiles import (
    COMPARE_LABELS,
    COMPARE_VALUES,
    DEFAULT_EXCLUDES,
    DEFAULT_PROFILE,
    get_patterns,
    load_profiles,
    persist_profiles,
    sanitized_profile,
)
from rsync_gui.ssh import ssh_argv

if __name__ == "__main__":
    SyncApp().mainloop()
