"""A grouped view of the task's original ordered rsync exclude text."""

from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .profiles import DEFAULT_EXCLUDES, get_patterns

# Ordinary rsync comments keep disabled entries inert in older app versions too.
DISABLED = "# [停用] "
DEFAULTS = tuple(get_patterns(DEFAULT_EXCLUDES))
GROUPS = ("默认规则", "自定义目录", "自定义文件", "高级规则")


def group_index(pattern):
    if pattern in DEFAULTS:
        return 0
    if any(char in pattern for char in "*?[\\"):
        return 3
    return 1 if pattern.endswith("/") else 2


def custom_pattern(line):
    value = line.strip()
    if value.startswith(DISABLED):
        value = value[len(DISABLED):].strip()
    if not value or value.startswith("#") or value in DEFAULTS:
        return None
    return value


def change_custom(text, pattern, enabled):
    """Toggle in place, or remove with None, without disturbing other rules."""
    result = []
    found = False
    for line in text.splitlines(keepends=True):
        if custom_pattern(line) != pattern:
            result.append(line)
            continue
        if not found and enabled is not None:
            ending = line[len(line.rstrip("\r\n")):]
            result.append(("" if enabled else DISABLED) + pattern + ending)
        found = True
    return "".join(result)


def unique_rules(text):
    seen = set()
    lines = []
    for line in text.splitlines(keepends=True):
        pattern = line.strip()
        if pattern and not pattern.startswith("#"):
            if pattern in seen:
                continue
            seen.add(pattern)
        lines.append(line)
    return "".join(lines)


def grouped_rules(text):
    groups = [list(DEFAULTS), [], [], []]
    for pattern in dict.fromkeys(filter(None, map(custom_pattern, text.splitlines()))):
        index = group_index(pattern)
        if index:
            groups[index].append(pattern)
    for group in groups:
        group.sort(key=lambda p: [(len(x.lstrip("0")), x.lstrip("0")) if i % 2 else x for i, x in
                                 enumerate(re.split(r"([0-9]+)", p.casefold()))])
    return groups


def set_patterns(text, patterns, enabled):
    # Sorting is visual only. Never reorder existing lines or strip comments.
    if enabled:
        existing = set(get_patterns(text))
        additions = [p for p in dict.fromkeys(patterns) if p not in existing]
        if not additions:
            return text
        separator = "" if not text or text.endswith(("\n", "\r")) else "\n"
        return text + separator + "\n".join(additions)
    removed = set(patterns)
    return "".join(line for line in text.splitlines(keepends=True) if line.strip() not in removed)


class AddRule(simpledialog.Dialog):
    def __init__(self, app, index):
        self.index = index
        self.base = None
        if app.endpoints[app.source_id]["kind"] == "local":
            directory = app.source_dir.get().strip()
            if directory and Path(directory).is_dir():
                self.base = Path(directory).resolve()
        super().__init__(app, title="添加" + GROUPS[index])

    def body(self, master):
        hint = ("", "目录名或相对路径，例如 datasets/", "文件名或相对路径，例如 config.yaml",
                "rsync 模式，例如 *.log 或 **/temp/**")[self.index]
        ttk.Label(master, text=hint).grid(row=0, column=0, columnspan=2, sticky="w", pady=6)
        self.entry = ttk.Entry(master, width=38)
        self.entry.grid(row=1, column=0)
        if self.base and self.index in (1, 2):
            ttk.Button(master, text="浏览…", command=self.browse).grid(row=1, column=1, padx=4)
        return self.entry

    def browse(self):
        choose = filedialog.askdirectory if self.index == 1 else filedialog.askopenfilename
        path = choose(parent=self, initialdir=str(self.base))
        if not path:
            return
        try:
            relative = Path(path).relative_to(self.base)
        except ValueError:
            messagebox.showwarning("路径超出源目录", "请选择源目录内的项目。", parent=self)
            return
        if not relative.parts or any(c in str(relative) for c in "*?[\\\r\n"):
            messagebox.showwarning("无法直接添加", "请选择普通路径，特殊字符请使用高级规则。", parent=self)
            return
        self.entry.delete(0, "end")
        self.entry.insert(0, "/" + relative.as_posix())

    def validate(self):
        value = self.entry.get().strip()
        if not value.strip("/") or value.startswith("#") or "\n" in value or "\r" in value:
            messagebox.showwarning("规则无效", "请输入一条有效规则。", parent=self)
            return False
        if self.index == 1:
            value = value.rstrip("/") + "/"
        self.result = value
        return True


class RuleGroups(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.open_groups = {1, 2, 3}
        self.controls = []
        # Draw only the same glyph used by the diff table, without a native
        # checkbutton background or a clickable caption.
        style = ttk.Style(self)
        style.layout("Rule.TCheckbutton", [("Checkbutton.label", {"sticky": "nswe"})])
        style.configure("Rule.TCheckbutton", padding=0, anchor="center")
        self.menu = tk.Menu(self, tearoff=False)
        self.canvas = tk.Canvas(self, width=1, height=1, highlightthickness=0, borderwidth=0,
                                background=ttk.Style().lookup("TFrame", "background") or "#f0f0f0",
                                yscrollincrement=12)
        scroll = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas)
        window = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.body.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            app.bind(event, self._scroll, add="+")

    def _scroll(self, event):
        widget = event.widget
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is None or self.body.winfo_height() <= self.canvas.winfo_height():
            return
        if event.num in (4, 5):
            step = -3 if event.num == 4 else 3
        else:
            step = -event.delta if self.tk.call("tk", "windowingsystem") == "aqua" else -int(event.delta / 40)
        self.canvas.yview_scroll(step, "units")
        return "break"

    def set_running(self, running):
        for button in self.controls:
            button.configure(state="disabled" if running else "normal")

    def _toggle(self, index):
        self.open_groups.symmetric_difference_update({index})
        self.refresh()

    def _change(self, patterns, enabled):
        if self.app.running:
            return
        if not enabled and patterns == DEFAULTS and not messagebox.askyesno(
                "停用默认规则", "停用所有默认排除规则？原先排除的文件可能参与同步。", parent=self.app, default="no"):
            return
        self.app._set_excludes(set_patterns(self.app.exclude_rules, patterns, enabled))

    def _custom(self, pattern, enabled):
        if self.app.running:
            return
        self.app._set_excludes(change_custom(self.app.exclude_rules, pattern, enabled))
        if enabled is not None and pattern in self.custom_buttons:
            self.custom_buttons[pattern].focus_set()

    def _context(self, event, pattern):
        if self.app.running:
            return "break"
        self.custom_buttons[pattern].focus_set()
        self.menu.delete(0, "end")
        self.menu.add_command(label="移除规则", command=lambda: self._custom(pattern, None))
        self.menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _add(self, index):
        if self.app.running:
            return
        pattern = AddRule(self.app, index).result
        if not pattern:
            return
        self.open_groups.add(group_index(pattern))
        if pattern in get_patterns(self.app.exclude_rules):
            self.refresh()
            self.app.status.set("规则已存在：" + pattern)
            return
        if any(custom_pattern(line) == pattern for line in self.app.exclude_rules.splitlines()):
            self._custom(pattern, True)
        else:
            self._change([pattern], True)

    def refresh(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.controls.clear()
        active = set(get_patterns(self.app.exclude_rules))
        self.custom_buttons = {}
        self.rule_buttons = {}
        groups = grouped_rules(self.app.exclude_rules)
        for index in (1, 2, 3, 0):
            entries = groups[index]
            expanded = index in self.open_groups
            if index != 1:
                ttk.Separator(self.body).pack(fill="x", pady=3)
            header = ttk.Frame(self.body)
            header.pack(fill="x", pady=2)
            count = f"{len(active.intersection(entries))}/{len(entries)}"
            label = ("▾ " if expanded else "▸ ") + GROUPS[index] + f"（{count}）"
            title = ttk.Label(header, text=label, cursor="hand2", anchor="w", width=1)
            title.pack(side="left", fill="x", expand=True)
            title.bind("<Button-1>", lambda _, i=index: self._toggle(i))
            if index:
                action = ttk.Button(header, text="＋ 添加", width=0, command=lambda i=index: self._add(i))
            else:
                enable = not active.issuperset(DEFAULTS)
                action = ttk.Button(header, text="恢复默认" if enable else "全部停用", width=0,
                                    command=lambda: self._change(DEFAULTS, enable))
            action.pack(side="right")
            self.controls.append(action)
            if not expanded:
                continue
            for pattern in entries:
                row = ttk.Frame(self.body)
                row.pack(fill="x", padx=(8, 0), pady=1)
                checked = pattern in active
                command = (lambda p=pattern, on=not checked: self._custom(p, on)) if index else (
                    lambda p=pattern, on=not checked: self._change([p], on))
                button = ttk.Checkbutton(row, text="☑" if checked else "☐", style="Rule.TCheckbutton",
                                         takefocus=True, cursor="hand2", command=command)
                button.pack(side="left", padx=(0, 6))
                self.rule_buttons[pattern] = button
                info = ttk.Label(row, text=pattern, width=1, justify="left")
                info.pack(side="left", fill="x", expand=True)
                info.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 4)))
                if index:
                    self.custom_buttons[pattern] = button
                    for widget in (info, button):
                        widget.bind("<Button-3>", lambda e, p=pattern: self._context(e, p))
                        if self.tk.call("tk", "windowingsystem") == "aqua":
                            widget.bind("<Button-2>", lambda e, p=pattern: self._context(e, p))
                            widget.bind("<Control-Button-1>", lambda e, p=pattern: self._context(e, p))
                    for key in ("<Delete>", "<BackSpace>"):
                        button.bind(key, lambda _, p=pattern: self._custom(p, None))
                button.state(["!alternate", "selected" if checked else "!selected"])
                self.controls.append(button)
        self.set_running(self.app.running)
