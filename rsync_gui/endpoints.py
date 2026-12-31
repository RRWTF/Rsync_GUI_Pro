"""编辑任务中的单个端点，认证密码仅通过对话框结果交给当前运行会话。"""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .remote_browser import RemoteBrowser, browser_connection
from .ssh import read_ssh_aliases
from .appearance import wrapping_label


def choose_local_directory(parent, title, current):
    directory = os.path.expanduser(current.strip())
    initial = directory if os.path.isdir(directory) else None
    return filedialog.askdirectory(parent=parent, title=title, initialdir=initial)


def choose_endpoint_directory(parent, endpoint, password):
    if endpoint["kind"] == "local":
        return choose_local_directory(parent, "选择本机同步目录", endpoint["directory"])
    try:
        connection = browser_connection(endpoint, password)
    except ValueError as exc:
        messagebox.showerror("SSH 连接设置", str(exc), parent=parent)
        return None
    previous = parent.grab_current()
    path = RemoteBrowser(parent, connection, password).result
    if previous is not None:
        previous.grab_set()
    return path


class EndpointDialog(simpledialog.Dialog):
    """! @brief 编辑端点副本，确认后再提交，取消时保留原端点配置。"""

    def __init__(self, parent, endpoint: dict, names: set[str], password: str = ""):
        self.endpoint = endpoint.copy()
        self.names = names
        self.current_password = password
        super().__init__(parent, title="编辑同步端点")

    def body(self, master):
        self.resizable(True, True)
        master.pack_configure(fill="both", expand=True, padx=12, pady=10)
        master.columnconfigure(1, weight=1)
        self.vars = {}
        self.fields = {}
        remote = self.endpoint["kind"] == "ssh"
        labels = [("name", "名称"), ("directory", "同步目录")]
        if remote:
            labels.extend(
                [
                    ("host", "服务器 / SSH 别名"),
                    ("user", "SSH 用户"),
                    ("port", "SSH 端口"),
                    ("key_file", "私钥文件"),
                    ("jump_host", "跳板机"),
                ]
            )
        for row, (key, label) in enumerate(labels):
            ttk.Label(master, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=5)
            variable = tk.StringVar(value=self.endpoint.get(key, ""))
            self.vars[key] = variable
            if key in ("host", "jump_host"):
                field = ttk.Combobox(master, textvariable=variable, width=44, postcommand=self._refresh_aliases)
            else:
                field = ttk.Entry(master, textvariable=variable, width=46)
            field.grid(row=row, column=1, sticky="ew", padx=6, pady=5)
            self.fields[key] = field
            if key == "key_file":
                ttk.Button(master, text="浏览", command=self._browse_key).grid(row=row, column=2, padx=6)
            if key == "directory":
                ttk.Button(master, text="浏览", command=self._browse_directory).grid(row=row, column=2, padx=6)
        self.password = tk.StringVar(value=self.current_password if remote else "")
        if remote:
            self.fields["host"].bind("<<ComboboxSelected>>", self._choose_alias)
            row = len(labels)
            ttk.Label(master, text="密码（不保存）").grid(row=row, column=0, sticky="w", padx=6, pady=5)
            ttk.Entry(master, textvariable=self.password, show="*", width=46).grid(
                row=row, column=1, sticky="ew", padx=6, pady=5
            )
            wrapping_label(
                master,
                text="连接项留空时继承本机 SSH 配置。多个跳板机用逗号分隔。",
                style="Muted.TLabel",
            ).grid(row=row + 1, column=0, columnspan=3, sticky="ew", padx=6, pady=5)
        return self.fields["name"]

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(12, 4, 12, 12))
        ttk.Button(buttons, text="取消", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="保存端点", command=self.ok).pack(side="right", padx=(0, 8))
        buttons.pack(side="bottom", fill="x")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def _refresh_aliases(self):
        aliases = read_ssh_aliases(Path.home() / ".ssh" / "config")
        for key in ("host", "jump_host"):
            self.fields[key].configure(values=aliases)

    def _choose_alias(self, _event=None):
        for key in ("user", "port", "key_file", "jump_host"):
            self.vars[key].set("")
        self.password.set("")

    def _browse_key(self):
        path = filedialog.askopenfilename(parent=self, title="选择 SSH 私钥")
        if path:
            self.vars["key_file"].set(path)

    def _browse_directory(self):
        values = {key: var.get().strip() for key, var in self.vars.items()}
        values["kind"] = self.endpoint["kind"]
        path = choose_endpoint_directory(self, values, self.password.get())
        if path:
            self.vars["directory"].set(path)

    def validate(self):
        name = self.vars["name"].get().strip()
        if not name or len(name) > 80 or any(ord(char) < 32 for char in name):
            messagebox.showerror("名称错误", "端点名称应为 1～80 个字符，且不含控制字符。", parent=self)
            return False
        if name in self.names:
            messagebox.showerror("名称重复", "此任务已有同名端点。", parent=self)
            return False
        return True

    def apply(self):
        self.endpoint.update({key: variable.get().strip() for key, variable in self.vars.items()})
        self.result = self.endpoint, self.password.get()
