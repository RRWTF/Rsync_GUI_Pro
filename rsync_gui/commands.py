"""校验同步任务并构造 rsync、远程建目录和按文件同步命令。"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from .diff import MARKER, selected_file_path
from .profiles import get_patterns, remote_endpoints, transfer_profile
from .ssh import SSH_HOST, SSH_PORT, SSH_USER, ssh_argv, ssh_destination


def _validate_connection(host: str, user: str, port: str, jump_host: str) -> str:
    if not re.fullmatch(SSH_HOST, host):
        raise ValueError("服务器地址只支持 IPv4、域名或 SSH 别名。")
    if user and not re.fullmatch(SSH_USER, user):
        raise ValueError("用户名包含不支持的字符。")
    if port and (not re.fullmatch(SSH_PORT, port) or not 1 <= int(port) <= 65535):
        raise ValueError("SSH 端口必须是 1～65535 的整数。")
    if jump_host:
        hops = [hop.strip() for hop in jump_host.split(",")]
        # OpenSSH 用跳板地址生成代理命令，因此只接受纯连接参数。
        for hop in hops:
            match = re.fullmatch(rf"(?:{SSH_USER}@)?{SSH_HOST}(?::({SSH_PORT}))?", hop)
            if not match or (match[1] and not 1 <= int(match[1]) <= 65535):
                raise ValueError("跳板机格式为 [用户@]主机[:端口]，多台用逗号分隔。")
        jump_host = ",".join(hops)
    return jump_host


def _validate_remote_directory(remote: str) -> None:
    if not remote.startswith("/") or remote == "/" or not re.fullmatch(r"/[A-Za-z0-9_./-]+", remote):
        raise ValueError("远程目录必须是非根目录的绝对路径，只支持字母、数字、下划线、点、- 和 /。")
    if ".." in Path(remote).parts or Path(os.path.normpath(remote)) == Path("/"):
        raise ValueError("远程目录禁止 .. 和根目录。")


def validate_profile(p: dict, password: str = "") -> dict:
    """Validate before invoking external commands, especially rsync remote syntax."""
    p = transfer_profile(p)
    host, user, port = p["host"].strip(), p["user"].strip(), p["port"].strip()
    jump_host = p["jump_host"].strip()
    local, remote = p["local_dir"].strip(), p["remote_dir"].strip()
    remote_transfer = p["direction"] == "remote"
    if not host or (not local and not remote_transfer) or not remote:
        raise ValueError("请填写服务器地址或 SSH 别名，以及本地目录和远程目录。")
    jump_host = _validate_connection(host, user, port, jump_host)
    _validate_remote_directory(remote)
    if not remote_transfer and (not os.path.isabs(local) or Path(local).resolve() == Path("/")):
        raise ValueError("本地目录必须是非根目录的绝对路径。")
    if p["direction"] == "upload" and not os.path.isdir(local):
        raise ValueError(f"本地源目录不存在：{local}")
    keyfile = p["key_file"].strip()
    if keyfile:
        key = Path(keyfile).expanduser()
        if not key.is_file():
            raise ValueError(f"SSH 私钥文件不存在：{key}")
        keyfile = str(key)
    if not shutil.which("rsync") or not shutil.which("ssh"):
        raise ValueError("缺少 rsync 或 ssh。安装：sudo apt install rsync openssh-client")
    if password and not shutil.which("sshpass"):
        raise ValueError("密码登录需要 sshpass：sudo apt install sshpass；或留空使用 SSH 密钥。")
    if remote_transfer:
        for field in ("dest_host", "dest_user", "dest_port", "dest_dir"):
            p[field] = p[field].strip()
        p["dest_jump_host"] = _validate_connection(
            p["dest_host"], p["dest_user"], p["dest_port"], p["dest_jump_host"].strip())
        p["dest_key_file"] = p["dest_key_file"].strip()
        if p["dest_key_file"]:
            key = Path(p["dest_key_file"]).expanduser()
            if not key.is_file():
                raise ValueError(f"SSH 私钥文件不存在：{key}")
            p["dest_key_file"] = str(key)
        _validate_remote_directory(p["dest_dir"])
        p["dest_dir"] = p["dest_dir"].rstrip("/") + "/"
    p.update(
        host=host,
        user=user,
        port=port,
        key_file=keyfile,
        jump_host=jump_host,
        local_dir=local if remote_transfer else local.rstrip("/") + "/",
        remote_dir=remote.rstrip("/") + "/",
    )
    return p


def _remote_command(p: dict, password: str, command: list[str]) -> list[str]:
    # 每个参数单独引用，避免排除模式等内容被源服务器的 shell 展开。
    return ssh_argv(p, password) + [
        "-o",
        "StdinNull=no",
        ssh_destination(p["host"], p["user"]),
        shlex.join(command),
    ]


def _remote_transfer(p: dict, password: str, cmd: list[str]) -> list[str]:
    source, destination = remote_endpoints(p)
    cmd[cmd.index("-e") + 1] = shlex.join(ssh_argv(destination, ""))
    cmd.extend(
        [
            source["remote_dir"],
            f"{ssh_destination(destination['host'], destination['user'])}:{destination['remote_dir']}",
        ]
    )
    return _remote_command(source, password, cmd)


def _bridge_command(p, password, dest_password, dry_run, filelist=None, delete_missing=False):
    if dest_password and not shutil.which("sshpass"):
        raise ValueError("服务器 B 密码登录需要 sshpass。")
    command = [sys.executable, str(Path(__file__).with_name("bridge.py")), "--profile", json.dumps(p)]
    if dry_run:
        command.append("--dry-run")
    if filelist is not None:
        command.extend(["--filelist", str(filelist)])
    if delete_missing:
        command.append("--delete-missing")
    env = os.environ.copy()
    env["SSHPASS"] = password
    env["RSYNC_GUI_DEST_PASSWORD"] = dest_password
    return command, env


def build_rsync(p: dict, password: str, dry_run: bool, dest_password: str = "") -> tuple[list[str], dict[str, str]]:
    p = validate_profile(p, password)
    if p["direction"] == "remote" and p["remote_route"] == "bridge":
        return _bridge_command(p, password, dest_password, dry_run)
    if p["direction"] == "remote" and p["remote_reverse"]:
        password = dest_password
    ssh = ssh_argv(p, password)
    cmd = ["rsync", "-az", "--itemize-changes", f"--out-format={MARKER}|%i|%l|%n", "-e", shlex.join(ssh)]
    if p["omit_dir_times"]:
        cmd.append("--omit-dir-times")
    if p["compare_mode"] == "checksum":
        cmd.append("--checksum")
    if dry_run:
        cmd.extend(["--dry-run", "--stats"])
    else:
        cmd.append("--info=progress2")
    if p["use_delete"]:
        cmd.append("--delete")
    cmd.extend("--exclude=" + pat for pat in get_patterns(p["excludes"]))
    remote = f"{ssh_destination(p['host'], p['user'])}:{p['remote_dir']}"
    if p["direction"] == "remote":
        cmd = _remote_transfer(p, password, cmd)
    elif p["direction"] == "upload":
        cmd.extend([p["local_dir"], remote])
    else:
        cmd.extend([remote, p["local_dir"]])
    env = os.environ.copy()
    if password:
        env["SSHPASS"] = password
    return cmd, env


def build_remote_mkdir(p: dict, password: str) -> list[str]:
    """! @brief 确认同步后，在上传或远程互传的目标端创建目录。"""
    p = validate_profile(p, password)
    if p["direction"] == "remote":
        source, destination = remote_endpoints(p)
        command = ssh_argv(destination, "") + [
            ssh_destination(destination["host"], destination["user"]),
            "mkdir -p -- " + shlex.quote(destination["remote_dir"].rstrip("/")),
        ]
        return _remote_command(source, password, command)
    return ssh_argv(p, password) + [
        ssh_destination(p["host"], p["user"]),
        "mkdir -p -- " + shlex.quote(p["remote_dir"].rstrip("/")),
    ]


def build_selective_rsync(
    p: dict,
    password: str,
    filelist: Path,
    delete_missing: bool = False,
    dry_run: bool = False,
    dest_password: str = "",
):
    """rsync only explicit NUL-separated source paths; never recursive or --delete.

    For selected target-only entries, --delete-missing-args operates only on
    paths named in the file list. The normal directory-mirroring --delete is
    deliberately NEVER enabled in selective mode.
    """
    p = validate_profile(p, password)
    if p["direction"] == "remote" and p["remote_route"] == "bridge":
        return _bridge_command(p, password, dest_password, dry_run, filelist, delete_missing)
    if p["direction"] == "remote" and p["remote_reverse"]:
        password = dest_password
    ssh = ssh_argv(p, password)
    cmd = [
        "rsync",
        "-az",
        "--no-recursive",
        "--no-implied-dirs",
        "--itemize-changes",
        f"--out-format={MARKER}|%i|%l|%n",
        "-e",
        shlex.join(ssh),
        "--from0",
        "--files-from=" + ("-" if p["direction"] == "remote" else str(filelist)),
    ]
    if p["omit_dir_times"]:
        cmd.append("--omit-dir-times")
    if p["compare_mode"] == "checksum":
        cmd.append("--checksum")
    if delete_missing:
        cmd.append("--delete-missing-args")
    if dry_run:
        cmd.extend(["--dry-run", "--stats"])
    else:
        cmd.append("--info=progress2")
    cmd.extend("--exclude=" + pat for pat in get_patterns(p["excludes"]))
    remote = f"{ssh_destination(p['host'], p['user'])}:{p['remote_dir']}"
    if p["direction"] == "remote":
        cmd = _remote_transfer(p, password, cmd)
    else:
        cmd.extend([p["local_dir"], remote] if p["direction"] == "upload" else [remote, p["local_dir"]])
    env = os.environ.copy()
    if password:
        env["SSHPASS"] = password
    return cmd, env


def make_selection_jobs(p: dict, password: str, selected_rows: list[dict], dest_password: str = ""):
    """Return jobs and securely owned temporary file lists; caller must clean up."""
    regular, deletions = [], []
    for row in selected_rows:
        path = selected_file_path(row)
        if path is None:
            raise ValueError("选中项目包含目录或不支持的路径，请取消选择并重新预览。")
        (deletions if row["status"] == "删除" else regular).append(path)
    if not regular and not deletions:
        raise ValueError("请先勾选至少一个文件。")
    validate_profile(p, password)
    files = []
    jobs = []
    try:
        for names, deleting in ((regular, False), (deletions, True)):
            if not names:
                continue
            fd, filename = tempfile.mkstemp(prefix="rsync-gui-select-", suffix=".lst")
            path = Path(filename)
            files.append(path)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as f:
                for item in dict.fromkeys(names):
                    f.write(os.fsencode(item) + b"\x00")
            cmd, env = build_selective_rsync(p, password, path, delete_missing=deleting, dest_password=dest_password)
            jobs.append((cmd, env, "仅删除勾选路径" if deleting else "仅传输勾选文件"))
        return jobs, files
    except Exception:
        for path in files:
            path.unlink(missing_ok=True)
        raise
