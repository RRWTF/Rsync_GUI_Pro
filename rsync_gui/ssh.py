"""发现 OpenSSH 别名，并构造同步使用的 SSH 连接参数。"""

from __future__ import annotations

import glob
import re
import shlex
from pathlib import Path

SSH_HOST = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
SSH_USER = r"[A-Za-z_][A-Za-z0-9_.-]*"
SSH_PORT = r"[0-9]{1,5}"


def read_ssh_aliases(config: Path) -> list[str]:
    """! @brief 收集可选别名，连接时由 OpenSSH 处理匹配和优先级。"""
    aliases = set()
    visited = set()
    pending = [config]
    while pending:
        path = pending.pop()
        try:
            path = path.resolve()
            if path in visited or not path.is_file():
                continue
            visited.add(path)
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except (OSError, RuntimeError):
            continue
        for line in lines:
            directive = re.match(r"^\s*(host|include)(?:\s*=\s*|\s+)(.*)$", line, re.I)
            if not directive:
                continue
            try:
                args = shlex.split(directive[2], comments=True)
            except ValueError:
                continue
            if directive[1].lower() == "host":
                aliases.update(arg for arg in args if re.fullmatch(SSH_HOST, arg))
            else:
                for arg in args:
                    try:
                        # 用户配置中的相对 Include 路径以 ~/.ssh 为基准，嵌套文件也一样。
                        pattern = config.parent / Path(arg).expanduser()
                        pending.extend(Path(name) for name in glob.iglob(str(pattern)))
                    except (OSError, RuntimeError):
                        continue
    return sorted(aliases, key=lambda name: (name.casefold(), name))


def ssh_argv(p: dict, password: str) -> list[str]:
    # rsync 需要无终端的协议流，并通过 SSH 提供自己的远程命令。
    ssh = [
        "ssh",
        "-T",
        "-o",
        "RemoteCommand=none",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
    ]
    ssh.extend(["-o", "BatchMode=no" if password else "BatchMode=yes"])
    if p["port"]:
        ssh.extend(["-p", p["port"]])
    if p["jump_host"]:
        ssh.extend(["-J", p["jump_host"]])
    if p["key_file"]:
        ssh.extend(["-i", p["key_file"]])
    return (["sshpass", "-e"] if password else []) + ssh


def ssh_destination(host: str, user: str) -> str:
    """! @brief 用户留空时保留别名，使 OpenSSH 使用配置中的 User。"""
    return f"{user}@{host}" if user else host
