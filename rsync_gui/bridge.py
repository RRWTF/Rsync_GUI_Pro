"""通过本机转发 rsync 协议，两端 SSH 均使用本机的认证和配置。"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# 作为独立子进程运行，使取消信号覆盖 SSH 连接和协议转发线程。
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rsync_gui.commands import build_remote_mkdir, build_rsync, build_selective_rsync, validate_profile
from rsync_gui.profiles import remote_endpoints
from rsync_gui.ssh import ssh_argv, ssh_destination


# rsync 的远程 shell 适配器在源服务器执行，只依赖 Python 标准库。
REMOTE_SHELL = r"""
import os
import socket
import sys
import threading

token, port = sys.argv[1:3]
connection = socket.create_connection(("127.0.0.1", int(port)))
connection.sendall((token + "\0" + "\0".join(sys.argv[3:]) + "\0\0").encode())

def receive():
    try:
        while data := connection.recv(65536):
            offset = 0
            while offset < len(data):
                offset += os.write(1, data[offset:])
    except OSError:
        os._exit(1)
    # rsync 等待远程 shell 退出才关闭标准输入，因此目标 EOF 时应结束适配器。
    os._exit(0)

reader = threading.Thread(target=receive)
reader.start()
while data := os.read(0, 65536):
    connection.sendall(data)
connection.shutdown(socket.SHUT_WR)
reader.join()
"""


def _copy_to_socket(stream, connection):
    try:
        while chunk := os.read(stream.fileno(), 65536):
            connection.sendall(chunk)
        connection.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def _serve(listener, token, target, password, result, stopped, processes):
    """将源端请求的 rsync server 连接到本机认证的目标 SSH 会话。"""
    while not stopped.is_set():
        try:
            connection, _ = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            return
        with connection:
            connection.settimeout(10)
            header = bytearray()
            try:
                # 只读取握手，随后剩余字节属于 rsync 的二进制协议。
                while not header.endswith(b"\0\0"):
                    byte = connection.recv(1)
                    if not byte or len(header) >= 65536:
                        raise ValueError("中转握手无效")
                    header.extend(byte)
                fields = header[:-2].decode().split("\0")
                if fields[0] != token:
                    continue
                args = fields[1:]
                if (
                    args[:3] != ["bridge", "rsync", "--server"]
                    or args[-2:] != [".", target["remote_dir"]]
                    or "--sender" in args
                ):
                    raise ValueError("中转请求不是 rsync server")
                connection.settimeout(None)
                command = ssh_argv(target, password) + [
                    ssh_destination(target["host"], target["user"]),
                    shlex.join(args[1:]),
                ]
                env = {**os.environ, "SSHPASS": password}
                # 不把另一端密码传给此 SSH 进程。
                env.pop("RSYNC_GUI_DEST_PASSWORD", None)
                with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as remote:
                    processes.append(remote)
                    writer = threading.Thread(target=_copy_to_socket, args=(remote.stdout, connection), daemon=True)
                    writer.start()
                    try:
                        while chunk := connection.recv(65536):
                            remote.stdin.write(chunk)
                            remote.stdin.flush()
                    finally:
                        remote.stdin.close()
                    writer.join()
                    result.append(remote.wait())
                return
            except (OSError, ValueError) as exc:
                print(f"中转连接失败：{exc}", file=sys.stderr, flush=True)
                result.append(1)
                return


def transfer(profile, password, dest_password, dry_run=False, filelist=None, delete_missing=False):
    """! @brief 建立源端到本机的 SSH 转发，并由本机连接目标传递 rsync 协议。"""
    profile = validate_profile(profile, password)
    source, target = remote_endpoints(profile)
    source_password, target_password = (
        (dest_password, password) if profile["remote_reverse"] else (password, dest_password)
    )
    source_env = {**os.environ, "SSHPASS": source_password}
    source_env.pop("RSYNC_GUI_DEST_PASSWORD", None)
    target_env = {**source_env, "SSHPASS": target_password}
    with tempfile.TemporaryDirectory(prefix="rsync-gui-bridge-") as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.2)
        control = str(Path(directory, "ssh-control"))
        ssh = ssh_argv(source, source_password)
        host = ssh_destination(source["host"], source["user"])
        with tempfile.TemporaryFile() as errors:
            master = subprocess.Popen(
                ssh + ["-M", "-S", control, "-o", "ControlPersist=no", "-o", "ForkAfterAuthentication=no", "-N", host],
                env=source_env,
                stdout=subprocess.DEVNULL,
                stderr=errors,
            )
            stopped = threading.Event()
            thread = None
            processes = []
            try:
                deadline = time.monotonic() + 15
                while not Path(control).exists():
                    if master.poll() is not None or time.monotonic() > deadline:
                        errors.seek(0)
                        raise RuntimeError("源端 SSH 中转连接失败：" + errors.read().decode(errors="replace"))
                    time.sleep(0.05)
                forwarded = subprocess.run(
                    ssh
                    + [
                        "-S",
                        control,
                        "-O",
                        "forward",
                        "-R",
                        f"127.0.0.1:0:127.0.0.1:{listener.getsockname()[1]}",
                        host,
                    ],
                    env=source_env,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                port = int(forwarded.stdout.strip())
                if not dry_run:
                    local_target = {**target, "direction": "upload", "local_dir": directory}
                    subprocess.run(build_remote_mkdir(local_target, target_password), env=target_env, check=True)
                token = secrets.token_hex(24)
                remote_shell = shlex.join(["python3", "-c", REMOTE_SHELL, token, str(port)])
                direct = {**profile, "remote_route": "direct"}
                if filelist is None:
                    wrapped, _ = build_rsync(direct, password, dry_run, dest_password)
                else:
                    wrapped, _ = build_selective_rsync(
                        direct, password, filelist, delete_missing, dry_run, dest_password
                    )
                command = shlex.split(wrapped[-1])
                command[command.index("-e") + 1] = remote_shell
                command[-1] = "bridge:" + target["remote_dir"]
                result = []
                thread = threading.Thread(
                    target=_serve,
                    args=(listener, token, target, target_password, result, stopped, processes),
                    daemon=True,
                )
                thread.start()
                print("通过本机转发 rsync 数据流…", flush=True)
                # SSH 标准输入承载勾选清单，转发连接承载 rsync server 协议。
                with filelist.open("rb") if filelist is not None else open(os.devnull, "rb") as stdin:
                    completed = subprocess.run(
                        ssh
                        + ["-S", control, "-o", "StdinNull=no", "-o", "ControlMaster=no", host, shlex.join(command)],
                        env=source_env,
                        stdin=stdin,
                    )
                if completed.returncode:
                    return completed.returncode
                thread.join(timeout=10)
                if thread.is_alive() or result != [0]:
                    raise RuntimeError("目标端中转连接未正常结束")
                return 0
            finally:
                stopped.set()
                listener.close()
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=5)
                if master.poll() is None:
                    master.terminate()
                master.wait(timeout=5)
                if thread is not None:
                    thread.join(timeout=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--filelist", type=Path)
    parser.add_argument("--delete-missing", action="store_true")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(130))
    try:
        return transfer(
            json.loads(args.profile),
            os.environ.pop("SSHPASS", ""),
            os.environ.pop("RSYNC_GUI_DEST_PASSWORD", ""),
            args.dry_run,
            args.filelist,
            args.delete_missing,
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"本机中转失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
