"""目标多选与串行队列。每个目标独立生成 rsync 参数和勾选清单。"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from . import profiles
from .commands import build_rsync, make_selection_jobs


def choose_targets(app):
    if app.running:
        return
    anchor = app.target_combo
    popup = tk.Toplevel(app)
    popup.withdraw()
    popup.overrideredirect(True)
    popup.transient(app)
    panel = ttk.Frame(popup, padding=8, relief="solid", borderwidth=1)
    panel.pack(fill="both", expand=True)
    tools = ttk.Frame(panel)
    tools.pack(fill="x")
    choices = {}

    def mark(keys):
        for key, var in choices.items():
            var.set(key in keys)

    def apply():
        keys = [k for k, var in choices.items() if var.get()]
        if keys:
            popup.destroy()
            app._select_targets(keys)

    ttk.Button(tools, text="全选", width=5, command=lambda: mark(choices)).pack(side="left")
    ttk.Button(tools, text="清空", width=5, command=lambda: mark(())).pack(side="left")
    if app.failed_targets:
        ttk.Button(tools, text="仅失败", width=6, command=lambda: mark(app.failed_targets)).pack(side="left")
    ttk.Button(tools, text="取消", width=5, command=popup.destroy).pack(side="right")
    ok = ttk.Button(tools, text="确定", width=5, command=apply)
    ok.pack(side="right")
    area = ttk.Frame(panel)
    area.pack(fill="both", expand=True, pady=(6, 0))
    canvas = tk.Canvas(area, highlightthickness=0, width=max(400, anchor.winfo_width()))
    scroll = ttk.Scrollbar(area, command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    rows = ttk.Frame(canvas)
    window = canvas.create_window(0, 0, anchor="nw", window=rows)
    for key, endpoint in app.endpoints.items():
        if key == app.source_id:
            continue
        var = choices[key] = tk.BooleanVar(popup, key in app.target_ids)
        var.trace_add("write", lambda *_: ok.configure(
            state="normal" if any(v.get() for v in choices.values()) else "disabled"))
        label = app._endpoint_description(endpoint)
        if key in app.failed_targets:
            label = "失败 · " + label
        ttk.Checkbutton(rows, text=label, variable=var).pack(anchor="w", pady=3)
    canvas.pack(side="left", fill="both", expand=True)
    popup.update_idletasks()
    height = rows.winfo_reqheight()
    if height > 240:
        scroll.pack(side="right", fill="y")
    canvas.configure(height=min(height, 240), scrollregion=(0, 0, 0, height))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
    popup.update_idletasks()
    x = min(anchor.winfo_rootx(), app.winfo_screenwidth() - popup.winfo_reqwidth())
    y = anchor.winfo_rooty() + anchor.winfo_height()
    if y + popup.winfo_reqheight() > app.winfo_screenheight():
        y = anchor.winfo_rooty() - popup.winfo_reqheight()
    popup.geometry(f"+{max(0, x)}+{max(0, y)}")
    popup.bind("<Escape>", lambda _: popup.destroy())
    popup.bind("<Return>", lambda _: apply())
    popup.bind("<ButtonPress-1>", lambda e: popup.destroy() if e.widget == popup and
               not (0 <= e.x < popup.winfo_width() and 0 <= e.y < popup.winfo_height()) else None)
    popup.deiconify()
    popup.wait_visibility()
    popup.grab_set()
    ok.focus_set()


class TargetBatch:
    """Only start the next runner after the preceding terminal event."""

    def __init__(self, app, mode, selected=()):
        self.app = app
        self.mode = mode
        self.signature = app._signature()
        self.settings = app._settings()
        self.selected = {}
        for row in selected:
            self.selected.setdefault(row["target"], []).append(dict(row, path=row["relative"]))
        self.keys = list(app.target_ids if mode == "preview" else self.selected or app.preview_targets)
        self.index = -1
        self.results = []
        self.success = []
        self.failed = []
        self.cancelled = False

    def start(self):
        app = self.app
        if self.mode != "preview":
            lines = ["源端：" + app._endpoint_description(app.endpoints[app.source_id])]
            for key in self.keys:
                rows = self.selected.get(key) or [r for r in app.diff_records if r["target"] == key]
                deletes = sum(r["status"] == "删除" for r in rows)
                lines.append(f"→ {app._endpoint_description(app.endpoints[key])}（{len(rows)} 项，删除 {deletes}）")
                if self.selected:
                    lines.extend("    " + r["path"] for r in rows[:8])
                    if len(rows) > 8:
                        lines.append(f"    …另有 {len(rows) - 8} 项")
            if app.failed_targets:
                lines.append("跳过预览失败的目标：" + app._target_names(app.failed_targets))
            if self.selected:
                lines.append("只处理勾选项，不执行全量删除。")
            elif self.settings["use_delete"]:
                lines.append("⚠ 各目标中多余的文件将被删除。")
            lines.append("文件可能在预览后发生变化。确认按顺序同步？")
            if not messagebox.askyesno("确认批量同步", "\n".join(lines), parent=app, default="no"):
                return
        app._invalidate(clear_preview=self.mode == "preview")
        if self.mode == "preview":
            app.summary.set("正在逐台预览…")
        app.batch = self
        app._set_running(True)
        app._start_log("批量预览" if self.mode == "preview" else "顺序同步")
        app.tabs.select(app.diff_tab)
        self.advance()

    def advance(self):
        app = self.app
        self.index += 1
        if self.cancelled or self.index == len(self.keys):
            self.finish()
            return
        key = self.key = self.keys[self.index]
        name = app.endpoints[key]["name"]
        self.prefix = f"{self.index + 1}/{len(self.keys)} · {name}"
        self.group = f"{self.index + 1:02d} · " + name.replace("/", "／")
        self.rows = []
        state = "预览中" if self.mode == "preview" else "同步中"
        app.status.set(f"{self.prefix} · {state}")
        app.summary.set("  ·  ".join(self.results[-3:] + [f"{self.prefix} {state}"]))
        app.pct.set(100 * self.index / len(self.keys))
        app._log(self.prefix + " → " + app._endpoint_description(app.endpoints[key]))
        profile = profiles.transfer_profile(self.settings, key)
        password, dest = app._transfer_passwords(key)
        try:
            if self.mode == "selective":
                jobs, paths = make_selection_jobs(profile, password, self.selected[key], dest_password=dest)
                app.runner.start(None, None, self.mode, None, profile, password, jobs, paths)
            else:
                cmd, env = build_rsync(profile, password, self.mode == "preview", dest_password=dest)
                app.runner.start(cmd, env, self.mode, self.signature, profile, password)
        except (ValueError, OSError) as exc:
            app.q.put(("error", str(exc)))

    def handle(self, event):
        app = self.app
        kind = event[0]
        if kind == "rows":
            self.rows.extend(event[1])
            app.summary.set(f"{self.prefix} · 已扫描 {len(self.rows)} 项差异")
        elif kind == "progress":
            app.pct.set((100 * self.index + event[1]) / len(self.keys))
            app.status.set(f"{self.prefix} · 同步中 {event[1]}%")
        elif kind in ("done", "error"):
            if kind == "done" and event[4]:
                self.cancelled = True
            name = app.endpoints[self.key]["name"]
            if self.cancelled:
                self.results.append(name + " 已停止")
                app._log(self.prefix + " · 已停止")
            elif kind == "error" or event[3]:
                self.failed.append(self.key)
                self.results.append(name + " 失败")
                app._log(self.prefix + " · 失败：" + (event[1] if kind == "error" else f"退出码 {event[3]}"))
            else:
                self.success.append(self.key)
                result = "同步成功"
                if self.mode == "preview":
                    for row in self.rows:
                        relative = row["path"]
                        display = self.group + "/" + relative.removeprefix("./")
                        app.diff_records.append(dict(row, path=display, relative=relative, target=self.key))
                    result = f"预览成功 · {len(self.rows)} 项变化"
                self.results.append(name + " " + result)
                app._log(self.prefix + " · " + result)
            self.advance()

    def finish(self):
        app = self.app
        app.batch = None
        app._set_running(False)
        skipped = [] if self.mode == "preview" else app.failed_targets
        app.failed_targets = skipped + self.failed
        if self.mode == "preview":
            app.preview_targets = self.success
            app._show_preview_rows()
            if self.success and not self.cancelled and self.signature == app._signature():
                app.preview_ok = True
                app.preview_signature = self.signature
                app._refresh_select_controls()
        action = "预览" if self.mode == "preview" else "同步"
        if not self.cancelled:
            app.pct.set(100)
        status = action + ("已停止" if self.cancelled else "结束") + f" · 成功 {len(self.success)}/{len(self.keys)}"
        if skipped:
            status += f" · 跳过 {len(skipped)} 个预览失败目标"
        if app.failed_targets:
            status += " · 失败：" + app._target_names(app.failed_targets) + "（目标端 → 仅失败 可重试）"
        summary = app.summary.get() + "  ·  " if self.mode == "preview" else ""
        app.summary.set(summary + "  ·  ".join(self.results[:4]) +
                        ("  ·  更多见执行日志" if len(self.results) > 4 else ""))
        app.status.set(status)
        app._log(status)
        app._end_log()
