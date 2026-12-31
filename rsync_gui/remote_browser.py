"""通过当前端点的 SSH 连接浏览远程目录。"""

from __future__ import annotations

import os
import posixpath
import queue
import shutil
import subprocess
import tempfile
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

from .ssh import ssh_destination
from .commands import _remote_command, _validate_connection, _validate_remote_directory


def browser_connection(values, password):
    p = values.copy()
    if not p["host"]:
        raise ValueError("请先填写服务器地址或 SSH 别名。")
    p["jump_host"] = _validate_connection(p["host"], p["user"], p["port"], p["jump_host"])
    if p["key_file"]:
        key = Path(p["key_file"]).expanduser()
        if not key.is_file():
            raise ValueError(f"SSH 私钥文件不存在：{key}")
        p["key_file"] = str(key)
    if password and not shutil.which("sshpass"):
        raise ValueError("密码登录需要 sshpass，或留空使用 SSH 密钥。")
    return p


# 路径通过位置参数传递。用 NUL 分隔目录名，避免按空格或换行拆分。
_LIST = r"""
set -e
CDPATH=
cd -P "${1:-$HOME}"
if [ -n "$2" ]; then
    mkdir "./$2"
    cd -P "./$2"
fi
printf '%s\0' "$PWD"
find . -mindepth 1 -maxdepth 1 -type d -print0
"""


def close_connection(directory, destination):
    socket = Path(directory.name) / "ssh"
    try:
        if socket.exists():
            subprocess.run(["ssh", "-S", str(socket), "-O", "exit", destination],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        # 主连接另有空闲超时，退出命令失败时也不会永久驻留。
        pass
    finally:
        directory.cleanup()


def read_directory(connection, password, path, create, socket):
    if path and not path.startswith("/"):
        raise ValueError("请输入绝对路径，或留空进入主目录。")
    if create:
        if "/" in create or create in (".", "..") or not path:
            raise ValueError("请输入单个目录名。")
        _validate_remote_directory(posixpath.join(path, create))
    cmd = _remote_command(connection, password, ["sh", "-c", _LIST, "browse", path, create])
    # 仅覆盖浏览命令的复用设置，保留 sshpass 前缀及原有认证参数。
    cmd[-2:-2] = ["-S", socket, "-o", "ControlMaster=auto", "-o", "ControlPersist=60s"]
    env = os.environ.copy()
    if password:
        env["SSHPASS"] = password
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=30)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "SSH 连接失败，请检查认证信息。")
    fields = result.stdout.split(b"\0")
    if fields[-1] or not fields[0].startswith(b"/"):
        raise ValueError("无法识别远程目录列表，请检查 SSH 登录输出。")
    names = [item[2:].decode() for item in fields[1:-1] if item.startswith(b"./")]
    return fields[0].decode(), sorted(names, key=str.casefold)


class RemoteBrowser(simpledialog.Dialog):
    def __init__(self, parent, connection, password):
        self.connection = connection
        self.password = password
        self.current = ""
        self.names = []
        self.results = queue.Queue()
        self.busy = False
        # 使用短路径，避免 macOS 默认临时目录过长导致 Unix socket 绑定失败。
        directory = tempfile.TemporaryDirectory(prefix="rsync-gui-", dir="/tmp")
        self.socket = str(Path(directory.name) / "ssh")
        self.executor = ThreadPoolExecutor(max_workers=1)
        try:
            super().__init__(parent, title=f"选择远程目录 · {connection['host']}")
        finally:
            # 关闭窗口时可能仍在连接，排在当前请求后清理，避免留下迟到的主连接。
            destination = ssh_destination(connection["host"], connection["user"])
            self.executor.submit(close_connection, directory, destination)
            self.executor.shutdown(wait=False)

    def body(self, master):
        self.resizable(True, True)
        master.pack_configure(fill="both", expand=True, padx=12, pady=10)
        master.columnconfigure(0, weight=1)
        master.rowconfigure(2, weight=1)
        bar = ttk.Frame(master)
        bar.grid(row=0, column=0, sticky="w", pady=(0, 6))
        for label, action in [
            ("上一级", lambda: self.load(posixpath.dirname(self.current))),
            ("主目录", lambda: self.load("")),
            ("刷新", lambda: self.load(self.current)),
            ("新建目录", self.create_folder),
        ]:
            ttk.Button(bar, text=label, command=action).pack(side="left", padx=(0, 4))
        self.path = tk.StringVar(self, self.connection["directory"])
        entry = ttk.Entry(master, textvariable=self.path, width=58)
        entry.grid(row=1, column=0, sticky="ew")
        entry.bind("<Return>", lambda event: self.load(self.path.get()))
        self.tree = ttk.Treeview(master, show="tree", selectmode="browse", height=14)
        self.tree.grid(row=2, column=0, sticky="nsew", pady=6)
        scroll = ttk.Scrollbar(master, command=self.tree.yview)
        scroll.grid(row=2, column=1, sticky="ns", pady=6)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Double-1>", lambda e: self.enter(self.tree.identify_row(e.y)))
        self.tree.bind("<Return>", lambda e: self.enter(self.tree.focus()))
        self.hidden = tk.BooleanVar(self)
        ttk.Checkbutton(master, text="显示隐藏目录", variable=self.hidden,
                        command=self.render).grid(row=3, column=0, sticky="w")
        self.status = ttk.Label(master, wraplength=440)
        self.status.grid(row=4, column=0, sticky="w")
        self.after_idle(lambda: self.load(self.path.get()))
        return entry

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(12, 0, 12, 12))
        buttons.pack(fill="x")
        ttk.Button(buttons, text="取消", command=self.cancel).pack(side="right")
        self.choose = ttk.Button(buttons, text="选择此目录", command=self.ok)
        self.choose.pack(side="right", padx=6)
        self.bind("<Escape>", self.cancel)

    def enter(self, item):
        if item and not self.busy:
            self.load(posixpath.join(self.current, self.names[int(item)]))

    def create_folder(self):
        if self.busy or not self.current:
            return
        name = simpledialog.askstring("新建目录", f"在 {self.current} 下立即创建目录", parent=self)
        self.grab_set()
        if name:
            self.load(self.current, name)

    def load(self, path, create=""):
        if self.busy:
            return
        self.busy = True
        self.choose.state(["disabled"])
        self.status.configure(text="正在创建目录…" if create else "正在读取目录…")
        results = self.results
        args = self.connection, self.password, path, create, self.socket

        def worker():
            try:
                results.put(read_directory(*args))
            except subprocess.TimeoutExpired:
                results.put("连接超时，请检查网络后刷新。")
            except (OSError, ValueError) as exc:
                results.put(str(exc))

        self.executor.submit(worker)
        self.after(75, self.poll)

    def poll(self):
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            self.after(75, self.poll)
            return
        self.busy = False
        if isinstance(result, str):
            self.status.configure(text=result)
            if self.current:
                self.path.set(self.current)
        else:
            self.current, self.names = result
            self.path.set(self.current)
            self.render()
        if self.current:
            self.choose.state(["!disabled"])

    def render(self):
        self.tree.delete(*self.tree.get_children())
        for index, name in enumerate(self.names):
            if self.hidden.get() or not name.startswith("."):
                self.tree.insert("", "end", iid=str(index), text=name)
        if not self.busy:
            self.status.configure(text=f"{len(self.tree.get_children())} 个目录")

    def validate(self):
        if self.busy or not self.current:
            return False
        if self.path.get() != self.current:
            self.load(self.path.get())
            return False
        try:
            _validate_remote_directory(self.current)
        except ValueError as exc:
            messagebox.showerror("无法选择此目录", str(exc), parent=self)
            return False
        return True

    def apply(self):
        self.result = self.current
