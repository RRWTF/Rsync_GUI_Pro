"""排除规则的可拉伸编辑窗口。"""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext, simpledialog, ttk

from .profiles import get_patterns
from .appearance import style_editor, wrapping_label


class ExcludeDialog(simpledialog.Dialog):
    """! @brief 编辑规则副本，应用后再更新任务，取消时保留原规则。"""

    def __init__(self, parent, rules: str):
        self.rules = rules
        super().__init__(parent, title="编辑排除规则")

    def body(self, master):
        self.resizable(True, True)
        self.minsize(600, 380)
        master.pack_configure(fill="both", expand=True)
        master.columnconfigure(0, weight=1)
        master.rowconfigure(1, weight=1)
        shortcut = "⌘ Return" if self.tk.call("tk", "windowingsystem") == "aqua" else "Ctrl+Enter"
        wrapping_label(master, text=f"每行一个 rsync 模式；# 开头为注释。{shortcut} 应用。").grid(
            row=0, column=0, sticky="ew", padx=8, pady=(4, 10))
        self.editor = scrolledtext.ScrolledText(
            master, width=88, height=20, font=("Monospace", 10), undo=True, wrap="none",
            padx=10, pady=8,
        )
        self.editor.grid(row=1, column=0, sticky="nsew", padx=8)
        style_editor(self.editor)
        horizontal = ttk.Scrollbar(master, orient="horizontal", command=self.editor.xview)
        horizontal.grid(row=2, column=0, sticky="ew", padx=8)
        self.editor.configure(xscrollcommand=horizontal.set)
        self.count = tk.StringVar()
        ttk.Label(master, textvariable=self.count, style="Muted.TLabel").grid(
            row=3, column=0, sticky="w", padx=8, pady=8)
        self.editor.insert("1.0", self.rules)
        self.editor.edit_reset()
        self.editor.edit_modified(False)
        self.editor.bind("<<Modified>>", self._changed)
        self._update_count()
        return self.editor

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(12, 4, 12, 12))
        ttk.Button(buttons, text="取消", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="应用规则", command=self.ok).pack(side="right", padx=(0, 8))
        buttons.pack(fill="x")
        # Enter 留给多行编辑器输入换行，应用操作使用独立快捷键。
        self.bind("<Control-Return>", self.ok)
        if self.tk.call("tk", "windowingsystem") == "aqua":
            self.bind("<Command-Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def _changed(self, _event=None):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            self._update_count()

    def _update_count(self):
        self.count.set(f'{len(get_patterns(self.editor.get("1.0", "end-1c")))} 条有效排除规则')

    def apply(self):
        self.result = self.editor.get("1.0", "end-1c")
