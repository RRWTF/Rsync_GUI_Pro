"""协调 Tk 主窗口状态、任务操作和同步结果。"""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import shlex
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

from . import profiles
from .commands import build_rsync, make_selection_jobs
from .diff import STATUS_ALL, bytes_label, selected_file_path
from .layout import build_window
from .profiles import (
    COMPARE_LABELS,
    COMPARE_VALUES,
    DEFAULT_PROFILE,
    get_patterns,
    sanitized_profile,
)
from .reports import open_history_log, write_diff_csv
from .runner import SyncRunner
from .ssh import read_ssh_aliases, ssh_destination

APP_ICON_PATH = Path(__file__).parent.parent / "rsync-gui-pro.png"
MAX_TABLE_ROWS = 20000
MAX_LOG_LINES = 3500


class SyncApp(tk.Tk):
    def __init__(self):
        super().__init__(className="RsyncGUIPro")
        self.title("Rsync GUI Pro · SSH 文件同步")
        self._app_icon = None
        if APP_ICON_PATH.is_file():
            try:
                self._app_icon = tk.PhotoImage(file=str(APP_ICON_PATH))
                self.iconphoto(True, self._app_icon)
            except tk.TclError:
                pass  # Missing or unsupported icon: use the window manager default.

        self.geometry("1130x830")
        self.minsize(830, 630)
        self._loading = True
        self.dirty = False
        self.q = queue.Queue()
        self.runner = SyncRunner(self.q)
        self.running = False
        self.preview_ok = False
        self.preview_signature = None
        self.diff_records = []
        self.checked_rows: set[int] = set()
        self.selection_summary = tk.StringVar(value="已勾选 0 个文件（点击文件行即可勾选）")
        self.filter_var = tk.StringVar(value="全部")
        self.search_var = tk.StringVar()
        self.status = tk.StringVar(value="就绪：配置好任务后，先点击“预览差异”。")
        self.summary = tk.StringVar(value="尚无预览数据")
        self.route_summary = tk.StringVar(value="请先配置任务中的服务器和目录。")
        self.pct = tk.DoubleVar(value=0)
        self.profile_var = tk.StringVar()
        self.vars = {
            "direction": tk.StringVar(value="upload"),
            "host": tk.StringVar(),
            "user": tk.StringVar(),
            "port": tk.StringVar(value="22"),
            "key_file": tk.StringVar(),
            "jump_host": tk.StringVar(),
            "local_dir": tk.StringVar(),
            "remote_dir": tk.StringVar(),
            "use_delete": tk.BooleanVar(value=False),
            "compare_mode": tk.StringVar(value="quick"),
        }
        self.password = tk.StringVar()
        self.profiles = {}
        self.active_name = ""
        self.log_lines = 0
        self.logfile = None
        self._filter_after = None
        self._drain_after_id = None
        self.config_widgets = []
        build_window(self)
        for var in self.vars.values():
            var.trace_add("write", self._changed_value)
        self.password.trace_add("write", lambda *_: self._invalidate(clear_preview=True) if not self._loading else None)
        self.filter_var.trace_add("write", self._schedule_filter)
        self.search_var.trace_add("write", self._schedule_filter)
        try:
            self.profiles, name, migrated = profiles.load_profiles()
        except ValueError as exc:
            messagebox.showerror("配置读取失败", str(exc) + "\n将以空白任务启动，原文件未修改。")
            self.profiles, name, migrated = {"默认任务": DEFAULT_PROFILE.copy()}, "默认任务", False
        self._refresh_profiles()
        self._select_profile(name)
        self._loading = False
        if migrated:
            try:
                profiles.persist_profiles(self.profiles, self.active_name)
                self.status.set("已从旧版 config.json 导入配置，原配置仍保留。")
            except OSError as exc:
                messagebox.showwarning("导入完成但保存失败", str(exc))
        self._drain_after_id = self.after(90, self._drain)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _choose_compare_mode(self, _event=None):
        mode = COMPARE_VALUES.get(self.compare_choice.get(), "quick")
        self.vars["compare_mode"].set(mode)
        if mode == "checksum":
            self.status.set("已选择精确比较：将读取两端文件内容计算校验和，预览可能较慢。")
        else:
            self.status.set("已选择快速比较：根据文件大小和修改时间判断是否传输。")

    def _refresh_ssh_aliases(self):
        self.host_combo.configure(values=read_ssh_aliases(Path.home() / ".ssh" / "config"))

    def _choose_ssh_alias(self, _event=None):
        # 切换到别名时清除旧连接的覆盖项，避免沿用原任务的用户、端口或凭据。
        for field in ("user", "port", "key_file", "jump_host"):
            self.vars[field].set("")
        self.password.set("")

    def _show_settings(self):
        self.tabs.select(self.settings_tab)

    def _save_and_return(self):
        if self._save_profile():
            self.tabs.select(self.diff_tab)

    def _update_route_summary(self):
        p = self._settings()
        host = p["host"].strip() or "未设置主机"
        endpoint = ssh_destination(host, p["user"].strip())
        if port := p["port"].strip():
            endpoint += f":{port}"
        if jump_host := p["jump_host"].strip():
            endpoint += f"（经 {jump_host}）"
        local = p["local_dir"].strip() or "（未设置）"
        remote = p["remote_dir"].strip() or "（未设置）"
        direction = p["direction"]
        source, target = (local, remote) if direction == "upload" else (remote, local)
        count = len(get_patterns(p["excludes"]))
        safeguard = "⚠ 删除目标多余文件已开启" if p["use_delete"] else "不删除目标多余文件"
        compare_text = "精确比较（Checksum）" if p["compare_mode"] == "checksum" else "快速比较（时间戳）"
        self.route_summary.set(
            f"{endpoint}   ·   排除 {count} 条规则   ·   {safeguard}   ·   {compare_text}\n"
            f'{"上传" if direction == "upload" else "下载"}：{source}  →  {target}'
        )
        self.route_label.configure(foreground="#b91c1c" if p["use_delete"] else "#334155")

    def _changed_value(self, *_):
        if not self._loading:
            self.dirty = True
            self._update_route_summary()
            self._invalidate(clear_preview=True)

    def _changed_excludes(self, _=None):
        if self.exclude_text.edit_modified():
            self.exclude_text.edit_modified(False)
            self._changed_value()

    def _invalidate(self, clear_preview=False):
        self.preview_ok = False
        self.preview_signature = None
        self.checked_rows.clear()
        self._update_checked_summary()
        self._refresh_select_controls()
        # The old preview remains visible after a sync, but its checkboxes are stale.
        for iid in self.tree.get_children(""):
            idx = int(iid)
            self.tree.set(iid, "checked", "☐" if selected_file_path(self.diff_records[idx]) else "—")
        self.sync_btn.configure(state="disabled")
        if clear_preview and self.diff_records:
            self.diff_records.clear()
            self.tree.delete(*self.tree.get_children())
            self.summary.set("设置已修改，请重新预览差异。")

    def _settings(self) -> dict:
        result = {name: var.get() for name, var in self.vars.items()}
        result["excludes"] = self.exclude_text.get("1.0", "end-1c")
        return result

    def _signature(self):
        return (json.dumps(self._settings(), sort_keys=True, ensure_ascii=False), self.password.get())

    def _refresh_profiles(self):
        self.profile_combo.configure(values=list(self.profiles))

    def _select_profile(self, name):
        self._loading = True
        self.active_name = name
        self.profile_var.set(name)
        profile = sanitized_profile(self.profiles[name])
        for key, var in self.vars.items():
            var.set(profile[key])
        self.compare_choice.set(COMPARE_LABELS[profile["compare_mode"]])
        self.password.set("")
        self.exclude_text.delete("1.0", "end")
        self.exclude_text.insert("1.0", profile["excludes"])
        self.exclude_text.edit_modified(False)
        self.dirty = False
        self._loading = False
        self._invalidate(clear_preview=True)
        self._update_route_summary()
        self.status.set(f"已载入任务：{name}（密码不保存，需要时请重新输入）")

    def _store_current(self):
        self.profiles[self.active_name] = self._settings()

    def _save_profile(self):
        if self.running:
            return False
        self._store_current()
        try:
            profiles.persist_profiles(self.profiles, self.active_name)
        except OSError as e:
            messagebox.showerror("保存失败", str(e))
            return False
        self.dirty = False
        self.status.set(f"任务已保存：{self.active_name} → {profiles.PROFILES_FILE}")
        return True

    def _prompt_unsaved(self):
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel("任务尚未保存", f"是否保存“{self.active_name}”的修改？", default="yes")
        if ans is None:
            return False
        if ans:
            return self._save_profile()
        # Explicit discard: restore saved fields before switching/copying tasks.
        self._select_profile(self.active_name)
        return True

    def _switch_profile(self, _=None):
        new_name = self.profile_var.get()
        if self.running or not new_name or new_name == self.active_name:
            self.profile_var.set(self.active_name)
            return
        if not self._prompt_unsaved():
            self.profile_var.set(self.active_name)
            return
        self._select_profile(new_name)
        try:
            profiles.persist_profiles(self.profiles, self.active_name)
        except OSError as exc:
            messagebox.showwarning("保存当前选择失败", str(exc))

    def _ask_name(self, title, initial=""):
        name = simpledialog.askstring(title, "请输入任务名称：", initialvalue=initial, parent=self)
        if name is None:
            return None
        name = name.strip()
        if not name or len(name) > 80 or any(c in name for c in "/\\\n\r"):
            messagebox.showerror("名称错误", "任务名称不能为空、不能超过 80 字，且不能包含 /、\\ 或换行。")
            return None
        if name in self.profiles:
            if name == initial and name == self.active_name:
                return None  # unchanged rename is a no-op
            messagebox.showerror("名称重复", "该任务名称已存在。")
            return None
        return name

    def _new_profile(self):
        if self.running or not self._prompt_unsaved():
            return
        name = self._ask_name("新建任务")
        if not name:
            return
        self.profiles[name] = DEFAULT_PROFILE.copy()
        self._refresh_profiles()
        self._select_profile(name)
        self._save_profile()
        self._show_settings()

    def _copy_profile(self):
        if self.running or not self._prompt_unsaved():
            return
        name = self._ask_name("复制任务", self.active_name + "-副本")
        if not name:
            return
        self.profiles[name] = self._settings()
        self._refresh_profiles()
        self._select_profile(name)
        self._save_profile()
        self._show_settings()

    def _rename_profile(self):
        if self.running or not self._prompt_unsaved():
            return
        old = self.active_name
        name = self._ask_name("重命名任务", old)
        if not name:
            return
        self.profiles = {(name if k == old else k): v for k, v in self.profiles.items()}
        self._refresh_profiles()
        self._select_profile(name)
        self._save_profile()

    def _delete_profile(self):
        if self.running:
            return
        if len(self.profiles) == 1:
            messagebox.showinfo("无法删除", "至少保留一个任务，可以新建任务后再删除。")
            return
        if not messagebox.askyesno(
            "删除任务", f"确认删除任务“{self.active_name}”？\n不会删除任何实际文件。", default="no"
        ):
            return
        self.profiles.pop(self.active_name)
        self._refresh_profiles()
        self._select_profile(next(iter(self.profiles)))
        self._save_profile()

    def _browse_local(self):
        cur = self.vars["local_dir"].get()
        path = filedialog.askdirectory(parent=self, initialdir=cur if os.path.isdir(cur) else str(Path.home()))
        if path:
            self.vars["local_dir"].set(path)

    def _browse_key(self):
        path = filedialog.askopenfilename(parent=self, title="选择 SSH 私钥")
        if path:
            self.vars["key_file"].set(path)

    def _clear_log(self):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        self.log_lines = 0

    def _log(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        self.log_lines += 1
        if self.log_lines > MAX_LOG_LINES:
            self.output.delete("1.0", "501.0")
            self.log_lines -= 500
        self.output.see("end")
        self.output.configure(state="disabled")
        if self.logfile:
            try:
                self.logfile.write(text + "\n")
                self.logfile.flush()
            except OSError:
                pass

    def _start_log(self, title):
        self._end_log()
        try:
            self.logfile, path = open_history_log(self.active_name)
            self._log(f'========== {title} · {dt.datetime.now().isoformat(timespec="seconds")} ==========')
            self._log(f"任务：{self.active_name}；日志路径：{path}")
        except OSError as exc:
            self.logfile = None
            self._log(f"⚠ 无法写入历史日志：{exc}")

    def _end_log(self):
        if self.logfile:
            try:
                self.logfile.close()
            except OSError:
                pass
        self.logfile = None

    def _export_log(self):
        path = filedialog.asksaveasfilename(
            parent=self,
            title="保存当前窗口日志",
            defaultextension=".log",
            filetypes=[("日志", "*.log"), ("文本", "*.txt")],
        )
        if path:
            try:
                Path(path).write_text(self.output.get("1.0", "end-1c"), encoding="utf-8")
                self.status.set(f"日志已导出：{path}")
            except OSError as exc:
                messagebox.showerror("导出失败", str(exc))

    def _export_csv(self):
        if not self.diff_records:
            messagebox.showinfo("没有差异", "请先完成一次同步预览（或预览结果为空）。")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="导出全部预览差异", defaultextension=".csv", filetypes=[("CSV", "*.csv")]
        )
        if not path:
            return
        try:
            write_diff_csv(path, self.diff_records, self.checked_rows)
            self.status.set(f"已导出 {len(self.diff_records)} 条差异：{path}")
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc))

    def _set_running(self, value):
        self.running = value
        self.preview_btn.configure(state="disabled" if value else "normal")
        self.cancel_btn.configure(state="normal" if value else "disabled")
        for w in self.manage_buttons:
            w.configure(state="disabled" if value else "normal")
        for w in self.config_widgets + self.direction_radios + [self.delete_check, self.settings_button]:
            w.configure(state="disabled" if value else "normal")
        self.compare_combo.configure(state="disabled" if value else "readonly")
        self.profile_combo.configure(state="disabled" if value else "readonly")
        self.sync_btn.configure(state="disabled")
        self._refresh_select_controls()

    def preview(self):
        if self.running:
            return
        profile = self._settings()
        password = self.password.get()
        try:
            cmd, env = build_rsync(profile, password, dry_run=True)
        except ValueError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self._invalidate()
        signature = self._signature()
        self.diff_records = []
        self.tree.delete(*self.tree.get_children())
        self.summary.set("正在扫描...")
        self.pct.set(0)
        self._set_running(True)
        self.status.set("正在预览：不会传输或删除文件...")
        self._start_log("预览差异")
        self._log("执行：" + shlex.join(cmd))
        self.tabs.select(self.diff_tab)
        self.runner.start(cmd, env, mode="preview", signature=signature)

    def sync(self):
        if self.running or not self.preview_ok or self.preview_signature != self._signature():
            messagebox.showwarning("需要预览", "任务内容已改变或预览未成功，请重新预览。")
            return
        profile = self._settings()
        password = self.password.get()
        target = profile["remote_dir"] if profile["direction"] == "upload" else profile["local_dir"]
        device = "远程服务器" if profile["direction"] == "upload" else "本地电脑"
        deletes = sum(1 for row in self.diff_records if row["status"] == "删除")
        warning = "\n\n⚠ 已启用 --delete：目标端额外文件会被删除。" if profile["use_delete"] else ""
        compare_info = COMPARE_LABELS[profile["compare_mode"]]
        msg = (
            f"目标：{device}\n目录：{target}\n比较方式：{compare_info}\n\n"
            f"预览发现 {len(self.diff_records)} 项变化，其中删除 {deletes} 项。"
            f"{warning}\n\n文件在预览后仍可能发生变化，是否执行真实同步？"
        )
        if not messagebox.askyesno("确认执行同步", msg, default="no"):
            return
        try:
            cmd, env = build_rsync(profile, password, dry_run=False)
        except ValueError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self._invalidate()
        self.pct.set(0)
        self._set_running(True)
        self.status.set("正在执行同步...")
        self._start_log("正式同步")
        self._log("执行：" + shlex.join(cmd))
        self.tabs.select(self.diff_tab)
        self.runner.start(cmd, env, mode="sync", signature=None, profile=profile, password=password)

    def _update_checked_summary(self):
        count = len(self.checked_rows)
        deletes = sum(
            1 for i in self.checked_rows if i < len(self.diff_records) and self.diff_records[i]["status"] == "删除"
        )
        self.selection_summary.set(
            f"已勾选 {count} 项" + (f"（删除 {deletes}）" if deletes else "") + " · 筛选不会清除已勾选项目"
        )

    def _refresh_select_controls(self):
        can_choose = self.preview_ok and not self.running
        self.select_visible_btn.configure(state="normal" if can_choose else "disabled")
        self.clear_checked_btn.configure(state="normal" if can_choose and self.checked_rows else "disabled")
        self.selective_btn.configure(state="normal" if can_choose and self.checked_rows else "disabled")

    def _toggle_checked(self, iid: str):
        if self.running or not self.preview_ok or not self.tree.exists(iid):
            return
        idx = int(iid)
        if selected_file_path(self.diff_records[idx]) is None:
            self.status.set("目录行或特殊路径不能单独同步，请勾选具体文件。")
            return
        if idx in self.checked_rows:
            self.checked_rows.remove(idx)
        else:
            self.checked_rows.add(idx)
        self.tree.set(iid, "checked", "☑" if idx in self.checked_rows else "☐")
        self.tree.focus(iid)
        self.tree.selection_set(iid)
        self._update_checked_summary()
        self._refresh_select_controls()

    def _click_diff_row(self, event):
        if self.tree.identify_region(event.x, event.y) not in ("cell", "tree"):
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle_checked(iid)
            return "break"

    def _space_diff_row(self, _event):
        iid = self.tree.focus()
        if iid:
            self._toggle_checked(iid)
            return "break"

    def _check_visible(self):
        if self.running or not self.preview_ok:
            return
        for iid in self.tree.get_children(""):
            idx = int(iid)
            if selected_file_path(self.diff_records[idx]) is not None:
                self.checked_rows.add(idx)
                self.tree.set(iid, "checked", "☑")
        self._update_checked_summary()
        self._refresh_select_controls()

    def _clear_checked(self):
        if self.running or not self.preview_ok:
            return
        self.checked_rows.clear()
        for iid in self.tree.get_children(""):
            self.tree.set(iid, "checked", "☐" if selected_file_path(self.diff_records[int(iid)]) else "—")
        self._update_checked_summary()
        self._refresh_select_controls()

    def sync_selected(self):
        if self.running or not self.preview_ok or self.preview_signature != self._signature():
            messagebox.showwarning("需要重新预览", "请先完成差异预览，再选择文件。")
            return
        selected = [self.diff_records[i] for i in sorted(self.checked_rows)]
        if not selected:
            messagebox.showinfo("未选择文件", "请在差异表中点击文件行进行勾选。")
            return
        profile = self._settings()
        password = self.password.get()
        target = profile["remote_dir"] if profile["direction"] == "upload" else profile["local_dir"]
        deletes = sum(row["status"] == "删除" for row in selected)
        # Selection is explicit: display affected paths, not only a count.
        names = "\n".join("  • " + rec["path"] for rec in selected[:15])
        more = f"\n  …其余 {len(selected) - 15} 项" if len(selected) > 15 else ""
        msg = (
            f"仅执行以下 {len(selected)} 个已勾选项目（删除 {deletes} 个）：\n\n{names}{more}"
            f'\n\n目标目录：{target}\n比较方式：{COMPARE_LABELS[profile["compare_mode"]]}'
            "\n不会运行全量 --delete；只有勾选的删除文件会被尝试删除。"
            "\n文件可能在预览后发生变化，是否继续？"
        )
        if not messagebox.askyesno("确认仅同步已勾选文件", msg, default="no"):
            return
        try:
            jobs, temp_paths = make_selection_jobs(profile, password, selected)
        except (ValueError, OSError) as exc:
            messagebox.showerror("无法创建同步清单", str(exc))
            return
        self._invalidate()
        self.pct.set(0)
        self._set_running(True)
        self.status.set(f"准备同步 {len(selected)} 个指定文件...")
        self._start_log("选择性同步")
        self._log(f"明确勾选 {len(selected)} 项，含删除 {deletes} 项；禁用全量 --delete。")
        for job_cmd, _, stage in jobs:
            self._log(f"{stage}：" + shlex.join(job_cmd))
        self.tabs.select(self.diff_tab)
        self.runner.start(
            None,
            None,
            mode="selective",
            signature=None,
            profile=profile,
            password=password,
            selective_jobs=jobs,
            temp_paths=temp_paths,
        )

    def _drain(self):
        try:
            for _ in range(180):
                try:
                    msg = self.q.get_nowait()
                except queue.Empty:
                    break
                kind = msg[0]
                if kind == "log":
                    self._log(msg[1])
                elif kind == "rows":
                    self.diff_records.extend(msg[1])
                    if self.logfile:
                        try:
                            self.logfile.writelines(
                                f"{r['status']} | {r['bytes']} B | {r['path']} | {r['code']}\n" for r in msg[1]
                            )
                            self.logfile.flush()
                        except OSError:
                            pass
                    self.summary.set(f"预览中：已扫描到 {len(self.diff_records)} 项变化...")
                elif kind == "progress":
                    self.pct.set(msg[1])
                    self.status.set(f"正在同步... {msg[1]}%（rsync 估算）")
                elif kind == "done":
                    _, mode, signature, code, cancelled = msg
                    self._set_running(False)
                    self._log(f"退出码：{code}" + ("（用户取消）" if cancelled else ""))
                    self._end_log()
                    if mode == "preview":
                        self._render_rows()
                        self._update_summary()
                    if mode == "preview" and code == 0 and not cancelled and signature == self._signature():
                        self.preview_ok = True
                        self.preview_signature = signature
                        self.sync_btn.configure(state="normal")
                        self._refresh_select_controls()
                        self.status.set(f"预览成功：共 {len(self.diff_records)} 项变化。核对后可执行同步。")
                    elif mode in ("sync", "selective") and code == 0 and not cancelled:
                        self.pct.set(100)
                        self.status.set("同步完成。建议再次预览以核对状态。")
                    else:
                        self._invalidate()
                        self.status.set("任务已取消。" if cancelled else f"任务失败（退出码 {code}），请查看日志。")
                elif kind == "error":
                    self._set_running(False)
                    self._invalidate()
                    self._log("错误：" + msg[1])
                    self._end_log()
                    self.status.set("任务失败或被取消，请查看日志。")
        finally:
            if self.winfo_exists():
                self._drain_after_id = self.after(90, self._drain)

    def _update_summary(self):
        counts = Counter(row["status"] for row in self.diff_records)
        texts = [f"合计 {len(self.diff_records)}"]
        texts.extend(f"{name} {counts[name]}" for name in STATUS_ALL[1:] if counts[name])
        if len(self.diff_records) > MAX_TABLE_ROWS:
            texts.append(f"（每次最多展示 {MAX_TABLE_ROWS} 行，可导出完整 CSV）")
        self.summary.set("  ·  ".join(texts))

    def _schedule_filter(self, *_):
        if self._filter_after is not None:
            self.after_cancel(self._filter_after)
        self._filter_after = self.after(220, self._render_rows)

    def _render_rows(self):
        self._filter_after = None
        status = self.filter_var.get()
        query = self.search_var.get().casefold().strip()
        self.tree.delete(*self.tree.get_children())
        count = 0
        for idx, row in enumerate(self.diff_records):
            if status != "全部" and row["status"] != status:
                continue
            if query and query not in row["path"].casefold():
                continue
            if count >= MAX_TABLE_ROWS:
                break
            checked = ("☑" if idx in self.checked_rows else "☐") if selected_file_path(row) else "—"
            self.tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(checked, row["status"], bytes_label(row["bytes"]), row["path"], row["code"], row["bytes"]),
                tags=(row["status"],),
            )
            count += 1
        if self.diff_records and (status != "全部" or query):
            self.status.set(
                f"当前筛选显示 {count} 行（最多 {MAX_TABLE_ROWS} 行），全部预览 {len(self.diff_records)} 行。"
            )

    def _sort_by(self, column):
        values = [(self.tree.set(node, column), node) for node in self.tree.get_children("")]
        if not values:
            return
        rev = getattr(self, "_sort_state", (None, False))
        reverse = not rev[1] if rev[0] == column else False
        if column == "size":

            def key(item):
                return int(self.tree.set(item[1], "bytes_raw"))

        else:

            def key(item):
                return item[0].casefold()

        values.sort(key=key, reverse=reverse)
        for index, (_, node) in enumerate(values):
            self.tree.move(node, "", index)
        self._sort_state = (column, reverse)

    def cancel(self):
        if not self.running:
            return
        self.runner.cancel()
        self._log("已请求停止任务...")

    def destroy(self):
        for event_id in (self._drain_after_id, self._filter_after):
            if event_id:
                try:
                    self.after_cancel(event_id)
                except tk.TclError:
                    pass
        self._end_log()
        super().destroy()

    def _on_close(self):
        if self.running:
            messagebox.showwarning("同步正在运行", "请先点击“停止任务”并等待程序显示任务结束。")
            return
        if not self._prompt_unsaved():
            return
        self._end_log()
        self.destroy()
