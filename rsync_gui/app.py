"""协调 Tk 主窗口状态、任务操作和同步结果。"""

from __future__ import annotations

import datetime as dt
import json
import queue
import shlex
import tkinter as tk
import uuid
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog

from . import profiles
from .batch import TargetBatch
from .appearance import configure_appearance
from .commands import build_rsync, make_selection_jobs
from .diff import STATUS_ALL, bytes_label, selected_file_path
from .layout import build_window, refresh_endpoint_rows
from .endpoints import EndpointDialog, choose_endpoint_directory, choose_local_directory
from .excludes import ExcludeDialog
from .rule_groups import unique_rules
from .profiles import (
    COMPARE_LABELS,
    COMPARE_VALUES,
    DEFAULT_PROFILE,
    get_patterns,
)
from .reports import open_history_log, write_diff_csv
from .runner import SyncRunner
from .ssh import ssh_destination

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

        configure_appearance(self)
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
        self.directory_search = tk.StringVar()
        self.directory_scope = ""
        self.current_directory = tk.StringVar(value="全部目录")
        self.depth_choice = tk.StringVar(value="全部")
        self.navigation_mode = tk.StringVar(value="树形目录")
        self.status = tk.StringVar(value="就绪：配置好任务后，先点击“预览差异”。")
        self.summary = tk.StringVar(value="尚无预览数据")
        self.route_summary = tk.StringVar(value="请先配置任务中的服务器和目录。")
        self.exclude_summary = tk.StringVar(value="0 条规则")
        self.pct = tk.DoubleVar(value=0)
        self.progress_text = tk.StringVar(value="0%（估算）")
        self.pct.trace_add("write", lambda *_: self.progress_text.set(f"{self.pct.get():.0f}%（估算）"))
        self.profile_var = tk.StringVar()
        self.vars = {
            "remote_route": tk.StringVar(value="bridge"),
            "use_delete": tk.BooleanVar(value=False),
            "omit_dir_times": tk.BooleanVar(value=True),
            "compare_mode": tk.StringVar(value="quick"),
        }
        self.endpoints = {}
        self.endpoint_passwords = {}
        self.source_id = ""
        self.target_ids = []
        self.failed_targets = []
        self.preview_targets = []
        self.batch = None
        self.source_choice = tk.StringVar()
        self.target_choice = tk.StringVar()
        self.source_dir = tk.StringVar()
        self.target_dir = tk.StringVar()
        self.profiles = {}
        self.active_name = ""
        self.log_lines = 0
        self.logfile = None
        self._filter_after = None
        self._nav_after = None
        self._drain_after_id = None
        self.config_widgets = []
        build_window(self)
        for var in self.vars.values():
            var.trace_add("write", self._changed_value)
        self.source_dir.trace_add("write", self._directory_changed)
        self.target_dir.trace_add("write", self._directory_changed)
        self.filter_var.trace_add("write", self._schedule_filter)
        self.search_var.trace_add("write", self._schedule_filter)
        self.directory_search.trace_add("write", self._schedule_directory_filter)
        try:
            self.navigation_mode.set(profiles.load_navigation_mode())
        except ValueError as exc:
            messagebox.showwarning("界面设置读取失败", str(exc), parent=self)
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

    @property
    def target_id(self):
        return self.target_ids[0]

    def _target_names(self, keys):
        return "、".join(self.endpoints[k]["name"] for k in keys)

    def _target_state(self):
        multi = len(self.target_ids) > 1
        for button in (self.swap_button, self.target_browse):
            button.configure(state="disabled" if self.running or multi else "normal")
        self.target_entry.configure(state="disabled" if self.running else "readonly" if multi else "normal")

    def _refresh_endpoint_choices(self):
        loading = self._loading
        self._loading = True
        try:
            self.source_combo.configure(values=[endpoint["name"] for endpoint in self.endpoints.values()])
            multi = len(self.target_ids) > 1
            self._target_state()
            self.source_choice.set(self.endpoints[self.source_id]["name"])
            label = f"已选 {len(self.target_ids)} 个目标" if multi else self.endpoints[self.target_id]["name"]
            self.target_choice.set(label + "  ▾")
            self.source_dir.set(self.endpoints[self.source_id]["directory"])
            self.target_dir.set("使用各目标端点的目录" if multi else self.endpoints[self.target_id]["directory"])
            refresh_endpoint_rows(self)
        finally:
            self._loading = loading

    def _select_source(self, _event=None):
        if self.running:
            return
        selected = next(key for key, endpoint in self.endpoints.items()
                        if endpoint["name"] == self.source_choice.get())
        if selected in self.target_ids:
            self.target_ids = [k for k in self.target_ids if k != selected] or [self.source_id]
        self.source_id = selected
        self._refresh_endpoint_choices()
        self._changed_value()

    def _select_targets(self, keys):
        if self.running or not keys or keys == self.target_ids:
            return
        self.target_ids = list(keys)
        self._refresh_endpoint_choices()
        self._changed_value()

    def _swap_endpoints(self):
        if self.running or len(self.target_ids) != 1:
            return
        self.source_id, self.target_ids = self.target_id, [self.source_id]
        self._refresh_endpoint_choices()
        self._changed_value()

    def _browse_directory(self, *, target):
        if self.running or (target and len(self.target_ids) != 1):
            return
        key = self.target_id if target else self.source_id
        directory = self.target_dir if target else self.source_dir
        path = choose_endpoint_directory(self, self.endpoints[key], self.endpoint_passwords.get(key, ""))
        if path and path != directory.get():
            directory.set(path)

    def _directory_changed(self, *_):
        if self._loading:
            return
        self.endpoints[self.source_id]["directory"] = self.source_dir.get()
        if len(self.target_ids) == 1:
            self.endpoints[self.target_id]["directory"] = self.target_dir.get()
        for key in (self.source_id, self.target_id):
            self.endpoint_labels[key].configure(text=self._endpoint_description(self.endpoints[key]))
        self._changed_value()

    def _endpoint_description(self, endpoint):
        connection = "本机"
        if endpoint["kind"] == "ssh":
            connection = ssh_destination(endpoint["host"], endpoint["user"]) or "待配置 SSH"
            if endpoint["port"]:
                connection += ":" + endpoint["port"]
            if endpoint["jump_host"]:
                connection += "（经 " + endpoint["jump_host"] + "）"
        return f'{endpoint["name"]}（{connection}）  {endpoint["directory"] or "（未设置目录）"}'

    def _update_endpoint_buttons(self):
        for key, (edit, duplicate, delete) in self.endpoint_buttons.items():
            protected = self.endpoints[key]["kind"] == "local" or len(self.endpoints) <= 2
            edit.configure(state="disabled" if self.running else "normal")
            duplicate.configure(state="disabled" if self.running or self.endpoints[key]["kind"] == "local" else "normal")
            delete.configure(state="disabled" if self.running or protected else "normal")

    def _add_endpoint(self, copy_from=None):
        if self.running:
            return
        names = {endpoint["name"] for endpoint in self.endpoints.values()}
        if copy_from is None:
            endpoint = {field: "" for field in profiles.ENDPOINT_FIELDS}
            number = 1
            while f"远程 {number}" in names:
                number += 1
            name = f"远程 {number}"
        else:
            source = self.endpoints.get(copy_from)
            if not source or source["kind"] != "ssh":
                return
            endpoint = source.copy()
            number = 1
            while True:
                suffix = "-副本" if number == 1 else f"-副本{number}"
                name = source["name"][:80 - len(suffix)] + suffix
                if name not in names:
                    break
                number += 1
        endpoint.update(id=uuid.uuid4().hex, name=name, kind="ssh")
        dialog = EndpointDialog(self, endpoint, names)
        if dialog.result is None:
            return
        endpoint, password = dialog.result
        self.endpoints[endpoint["id"]] = endpoint
        self.endpoint_passwords[endpoint["id"]] = password
        self._refresh_endpoint_choices()
        self._changed_value()

    def _edit_endpoint(self, key):
        if self.running or key not in self.endpoints:
            return
        endpoint = self.endpoints[key]
        names = {other["name"] for other in self.endpoints.values() if other["id"] != endpoint["id"]}
        dialog = EndpointDialog(self, endpoint, names, self.endpoint_passwords.get(endpoint["id"], ""))
        if dialog.result is None:
            return
        endpoint, password = dialog.result
        self.endpoints[endpoint["id"]] = endpoint
        self.endpoint_passwords[endpoint["id"]] = password
        self._refresh_endpoint_choices()
        self._changed_value()

    def _delete_endpoint(self, key):
        if self.running or key not in self.endpoints:
            return
        endpoint = self.endpoints[key]
        if endpoint["kind"] == "local" or len(self.endpoints) <= 2:
            messagebox.showinfo("保留必要端点", "任务需要保留本机和至少一个远程端点。")
            return
        if not messagebox.askyesno("删除端点", f'从此任务中移除端点“{endpoint["name"]}”？', default="no"):
            return
        del self.endpoints[key]
        self.endpoint_passwords.pop(key, None)
        self.target_ids = [k for k in self.target_ids if k != key]
        if self.source_id == key:
            self.source_id = next((k for k in self.endpoints if k not in self.target_ids), None)
            if self.source_id is None:
                self.source_id = self.target_ids.pop(0)
        if not self.target_ids:
            self.target_ids = [next(k for k in self.endpoints if k != self.source_id)]
        self._refresh_endpoint_choices()
        self._changed_value()

    def _transfer_passwords(self, key=None):
        source, target = self.endpoints[self.source_id], self.endpoints[key or self.target_id]
        remote = target if source["kind"] == "local" else source
        password = self.endpoint_passwords.get(remote["id"], "")
        destination_password = (self.endpoint_passwords.get(target["id"], "")
                                if source["kind"] == target["kind"] == "ssh" else "")
        return password, destination_password

    def _show_settings(self):
        self.tabs.select(self.settings_tab)

    def _save_and_return(self):
        if self._save_profile():
            self.tabs.select(self.diff_tab)

    def _update_route_summary(self):
        source, target = self.endpoints[self.source_id], self.endpoints[self.target_id]
        if source["kind"] == "ssh" and any(self.endpoints[k]["kind"] == "ssh" for k in self.target_ids):
            self.remote_controls.pack(fill="x", pady=(4, 0))
        else:
            self.remote_controls.pack_forget()
        p = self._settings()
        safeguard = "⚠ 删除目标多余文件已开启" if p["use_delete"] else "不删除目标多余文件"
        compare = COMPARE_LABELS[p["compare_mode"]]
        self.exclude_summary.set(f'{len(get_patterns(p["excludes"]))} 条规则')
        self.route_summary.set(
            f'{source["name"]} → {self._target_names(self.target_ids)} · '
            f'排除 {len(get_patterns(p["excludes"]))} 条规则 · {safeguard} · {compare}'
        )
        self.route_label.configure(foreground=self.danger_color if p["use_delete"] else self.detail_color)

    def _changed_value(self, *_):
        if not self._loading:
            self.dirty = True
            self._update_route_summary()
            self._invalidate(clear_preview=True)

    def _set_excludes(self, text):
        if self.running or self.exclude_rules == text:
            return
        self.exclude_rules = text
        self.rule_groups.refresh()
        self._changed_value()

    def _edit_excludes(self):
        if self.running:
            return
        dialog = ExcludeDialog(self, self.exclude_rules)
        if dialog.result is not None and dialog.result != self.exclude_rules:
            self._set_excludes(unique_rules(dialog.result))

    def _invalidate(self, clear_preview=False):
        self.preview_ok = False
        self.preview_signature = None
        self.checked_rows.clear()
        self._update_checked_summary()
        self._refresh_select_controls()
        self.sync_btn.configure(state="disabled")
        if clear_preview and (self.diff_records or self.preview_targets or self.failed_targets):
            self.diff_records.clear()
            self.tree.delete(*self.tree.get_children())
            self.summary.set("设置已修改，请重新预览差异。")
        if clear_preview:
            self.failed_targets = []
            self.preview_targets = []
            self._reset_directory_navigation()

    def _settings(self) -> dict:
        result = {name: var.get() for name, var in self.vars.items()}
        result.update(endpoints=[endpoint.copy() for endpoint in self.endpoints.values()],
                      source_id=self.source_id, target_id=self.target_id, target_ids=list(self.target_ids))
        result["excludes"] = self.exclude_rules
        return result

    def _signature(self):
        return (json.dumps(self._settings(), sort_keys=True, ensure_ascii=False),
                tuple(self._transfer_passwords(k) for k in self.target_ids))

    def _refresh_profiles(self):
        self.profile_combo.configure(values=list(self.profiles))

    def _select_profile(self, name):
        self._loading = True
        self.active_name = name
        self.profile_var.set(name)
        profile = profiles.task_profile(self.profiles[name])
        self.endpoints = {endpoint["id"]: endpoint for endpoint in profile["endpoints"]}
        self.source_id, self.target_ids = profile["source_id"], profile["target_ids"]
        self.endpoint_passwords = {}
        self._refresh_endpoint_choices()
        for key, var in self.vars.items():
            var.set(profile[key])
        self.compare_choice.set(COMPARE_LABELS[profile["compare_mode"]])
        self.exclude_rules = profile["excludes"]
        self.rule_groups.refresh()
        self.rule_groups.canvas.yview_moveto(0)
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

    def _export_task(self):
        if self.running:
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="导出当前任务", initialfile=self.active_name + ".json",
            defaultextension=".json", filetypes=[("任务文件", "*.json")])
        if not path:
            return
        try:
            profiles.export_task(Path(path), self.active_name, self._settings())
        except (OSError, ValueError) as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        self.status.set(f"已导出任务：{path}（不含密码和私钥内容）")

    def _confirm_import_directory(self, name, task):
        local = next(e for e in task["endpoints"] if e["kind"] == "local")
        previous = ""
        if name in self.profiles:
            saved = profiles.task_profile(self.profiles[name])
            previous = next(e["directory"] for e in saved["endpoints"] if e["kind"] == "local")
        if local["id"] not in (task["source_id"], *task["target_ids"]):
            # Remote-to-remote tasks do not need a local path on this device.
            local["directory"] = previous
            return True
        candidate = previous or local["directory"]
        if candidate:
            origin = "本机已有" if previous else "导出文件中的"
            keep = messagebox.askyesnocancel(
                "确认本机目录", f"任务“{name}”是否使用{origin}目录？\n{candidate}\n\n"
                "选择“否”可重新选择目录，选择“取消”将停止导入。",
                default="yes" if previous else "no", parent=self)
            if keep is None:
                return False
            if keep:
                local["directory"] = candidate
                return True
        directory = choose_local_directory(self, f"为“{name}”选择本机目录", candidate)
        if not directory:
            return False
        local["directory"] = directory
        return True

    def _import_task(self):
        if self.running:
            return
        path = filedialog.askopenfilename(parent=self, title="导入任务", filetypes=[("任务文件", "*.json")])
        if not path:
            return
        try:
            name, task = profiles.read_task(Path(path))
        except (OSError, ValueError, RecursionError) as exc:
            messagebox.showerror("导入失败", str(exc), parent=self)
            return
        if name in self.profiles:
            overwrite = messagebox.askyesnocancel(
                "任务已存在", f"是否覆盖本机任务“{name}”？\n选择“否”可改名导入。",
                default="cancel", parent=self)
            if overwrite is None:
                return
            if not overwrite:
                name = self._ask_name("改名导入", name[:77] + "-导入")
                if not name:
                    return
        if not self._prompt_unsaved():
            return
        if not self._confirm_import_directory(name, task):
            return
        merged = {**self.profiles, name: task}
        try:
            profiles.persist_profiles(merged, name)
        except OSError as exc:
            messagebox.showerror("导入失败", str(exc), parent=self)
            return
        self.profiles = merged
        self._refresh_profiles()
        self._select_profile(name)
        self.status.set(f"已导入“{name}”。请核对本地目录、SSH 私钥路径和删除选项后重新预览。")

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
        self.rule_groups.set_running(value)
        self.preview_btn.configure(state="disabled" if value else "normal")
        self.cancel_btn.configure(state="normal" if value else "disabled")
        for w in self.manage_buttons:
            w.configure(state="disabled" if value else "normal")
        for w in self.config_widgets + [self.delete_check, self.settings_button]:
            w.configure(state="disabled" if value else "normal")
        self.compare_combo.configure(state="disabled" if value else "readonly")
        self.profile_combo.configure(state="disabled" if value else "readonly")
        self._update_endpoint_buttons()
        self.source_combo.configure(state="disabled" if value else "readonly")
        self._target_state()
        self.sync_btn.configure(state="disabled")
        self._refresh_select_controls()

    def preview(self):
        if self.running:
            return
        if len(self.target_ids) > 1:
            TargetBatch(self, "preview").start()
            return
        profile = profiles.transfer_profile(self._settings())
        password, dest_password = self._transfer_passwords()
        try:
            cmd, env = build_rsync(profile, password, dry_run=True, dest_password=dest_password)
        except ValueError as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        self._invalidate()
        signature = self._signature()
        self.diff_records = []
        self.tree.delete(*self.tree.get_children())
        self._reset_directory_navigation()
        self.summary.set("正在扫描...")
        self.pct.set(0)
        self._set_running(True)
        self.status.set("正在预览：不会传输或删除文件...")
        self._start_log("预览差异")
        self._log("执行：" + shlex.join(cmd))
        self.tabs.select(self.diff_tab)
        self.runner.start(cmd, env, mode="preview", signature=signature)

    def _target_description(self):
        return self._endpoint_description(self.endpoints[self.target_id])

    def sync(self):
        if self.checked_rows:
            messagebox.showinfo("已有勾选项目", "请使用“仅同步已勾选文件”；如需同步全部差异，请先清空勾选。")
            return
        if self.running or not self.preview_ok or self.preview_signature != self._signature():
            messagebox.showwarning("需要预览", "任务内容已改变或预览未成功，请重新预览。")
            return
        if len(self.target_ids) > 1:
            TargetBatch(self, "sync").start()
            return
        profile = profiles.transfer_profile(self._settings())
        password, dest_password = self._transfer_passwords()
        target = self._target_description()
        device = "本地电脑" if profile["direction"] == "download" else "远程服务器"
        deletes = sum(1 for row in self.diff_records if row["status"] == "删除")
        warning = "\n\n⚠ 已启用 --delete：目标端额外文件会被删除。" if profile["use_delete"] else ""
        compare_info = COMPARE_LABELS[profile["compare_mode"]]
        msg = (
            f"源端：{self._endpoint_description(self.endpoints[self.source_id])}\n"
            f"目标：{device}\n目录：{target}\n比较方式：{compare_info}\n\n"
            f"预览发现 {len(self.diff_records)} 项变化，其中删除 {deletes} 项。"
            f"{warning}\n\n文件在预览后仍可能发生变化，是否执行真实同步？"
        )
        if not messagebox.askyesno("确认执行同步", msg, default="no"):
            return
        try:
            cmd, env = build_rsync(profile, password, dry_run=False, dest_password=dest_password)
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
        self.sync_btn.configure(state="normal" if can_choose and not self.checked_rows else "disabled")
        self.select_visible_btn.configure(state="normal" if can_choose else "disabled")
        self.clear_checked_btn.configure(state="normal" if can_choose and self.checked_rows else "disabled")
        self.selective_btn.configure(state="normal" if can_choose and self.checked_rows else "disabled")
        self._refresh_tree_checks()

    def _refresh_tree_checks(self):
        nodes = list(self._tree_nodes())
        if not nodes:
            return
        # 按完整预览统计，使筛选隐藏或超过显示上限的文件也参与目录勾选状态。
        directory_counts = {}
        for idx, row in enumerate(self.diff_records):
            path = selected_file_path(row)
            if path is None:
                continue
            parts = path.split("/")
            for depth in range(len(parts)):
                directory = "/".join(parts[:depth])
                counts = directory_counts.setdefault(directory, [0, 0])
                counts[0] += 1
                counts[1] += idx in self.checked_rows
        for iid in nodes:
            if iid.isdecimal():
                idx = int(iid)
                selectable = selected_file_path(self.diff_records[idx]) is not None
                state = ("☑" if idx in self.checked_rows else "☐") if selectable else "—"
            else:
                total, selected = directory_counts.get(iid.removeprefix("dir:"), (0, 0))
                if not total:
                    state = "—"
                elif not selected:
                    state = "☐"
                elif selected == total:
                    state = "☑"
                else:
                    state = "◩"
            self.tree.set(iid, "checked", state)

    def _toggle_checked(self, iid: str):
        if self.running or not self.preview_ok or not self.tree.exists(iid):
            return
        if iid.isdecimal():
            idx = int(iid)
            if selected_file_path(self.diff_records[idx]) is None:
                self.status.set("此文件路径不支持单独同步。")
                return
            indices = {idx}
        else:
            directory = iid.removeprefix("dir:")
            prefix = directory + "/" if directory else ""
            indices = {
                idx for idx, row in enumerate(self.diff_records)
                if (path := selected_file_path(row)) is not None and path.startswith(prefix)
            }
            if not indices:
                self.status.set("此目录没有可单独同步的文件差异。")
                return
        if indices <= self.checked_rows:
            self.checked_rows.difference_update(indices)
        else:
            self.checked_rows.update(indices)
        self.tree.focus(iid)
        self.tree.selection_set(iid)
        self._update_checked_summary()
        self._refresh_select_controls()

    def _click_diff_row(self, event):
        if self.tree.identify_region(event.x, event.y) not in ("cell", "tree"):
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            if not iid.isdecimal() and self.tree.identify_column(event.x) != "#1":
                # 展开箭头交给 Tk 自带绑定处理，避免一次点击触发两次切换。
                if self.tree.identify_element(event.x, event.y).endswith("indicator"):
                    return
                self.tree.item(iid, open=not self.tree.item(iid, "open"))
                self.tree.focus(iid)
                self.tree.selection_set(iid)
                return "break"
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
        for iid in self._tree_nodes():
            if not iid.isdecimal():
                continue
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
        if len(self.target_ids) > 1:
            TargetBatch(self, "selective", selected).start()
            return
        profile = profiles.transfer_profile(self._settings())
        password, dest_password = self._transfer_passwords()
        target = self._target_description()
        deletes = sum(row["status"] == "删除" for row in selected)
        # Selection is explicit: display affected paths, not only a count.
        names = "\n".join("  • " + rec["path"] for rec in selected[:15])
        more = f"\n  …其余 {len(selected) - 15} 项" if len(selected) > 15 else ""
        msg = (
            f"仅执行以下 {len(selected)} 个已勾选项目（删除 {deletes} 个）：\n\n{names}{more}"
            f'\n\n源端：{self._endpoint_description(self.endpoints[self.source_id])}'
            f'\n目标：{target}\n比较方式：{COMPARE_LABELS[profile["compare_mode"]]}'
            "\n不会运行全量 --delete；只有勾选的删除文件会被尝试删除。"
            "\n文件可能在预览后发生变化，是否继续？"
        )
        if not messagebox.askyesno("确认仅同步已勾选文件", msg, default="no"):
            return
        try:
            jobs, temp_paths = make_selection_jobs(profile, password, selected, dest_password=dest_password)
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

    def _show_preview_rows(self):
        self._refresh_depth_choices()
        self._rebuild_directory_navigation()
        self._render_rows()
        self._update_summary()

    def _drain(self):
        try:
            for _ in range(180):
                try:
                    msg = self.q.get_nowait()
                except queue.Empty:
                    break
                kind = msg[0]
                if self.batch is not None and kind != "log":
                    self.batch.handle(msg)
                    continue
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
                        self._show_preview_rows()
                    if mode == "preview" and code == 0 and not cancelled and signature == self._signature():
                        self.preview_ok = True
                        self.preview_signature = signature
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

    def _reset_directory_navigation(self):
        self.directory_scope = ""
        self.current_directory.set("全部目录")
        self._refresh_depth_choices()
        self._rebuild_directory_navigation()

    def _refresh_depth_choices(self):
        # 使用完整预览计算深度，避免导航搜索和节点显示上限缩短可选范围。
        max_depth = 0
        for row in self.diff_records:
            path = row["path"].removeprefix("./").rstrip("/")
            if path and path != ".":
                max_depth = max(max_depth, len(path.split("/")))
        values = ["全部"] + [f"{depth} 层" for depth in range(1, max_depth + 1)]
        self.depth_combo.configure(values=values)
        if self.depth_choice.get() not in values:
            self.depth_choice.set("全部")

    def _depth_limit(self):
        choice = self.depth_choice.get()
        return None if choice == "全部" else int(choice.split()[0])

    def _schedule_directory_filter(self, *_):
        if self._nav_after is not None:
            self.after_cancel(self._nav_after)
        self._nav_after = self.after(180, self._rebuild_directory_navigation)

    def _change_navigation_mode(self, _event=None):
        self._rebuild_directory_navigation()
        try:
            profiles.persist_navigation_mode(self.navigation_mode.get())
        except (OSError, ValueError) as exc:
            messagebox.showwarning("目录类别保存失败", str(exc), parent=self)

    def _rebuild_directory_navigation(self, _event=None):
        if self._nav_after is not None:
            self.after_cancel(self._nav_after)
            self._nav_after = None
        query = self.directory_search.get().casefold().strip()
        paths = {""}
        truncated = False
        for row in self.diff_records:
            path = row["path"].removeprefix("./").rstrip("/")
            parts = path.split("/") if path and path != "." else []
            if row["status"] != "目录" and not row["path"].endswith("/"):
                parts = parts[:-1]
            directory = "/".join(parts)
            if query and query not in directory.casefold():
                continue
            parents = {"/".join(parts[:depth]) for depth in range(1, len(parts) + 1)}
            missing = parents - paths
            if len(paths) + len(missing) > MAX_TABLE_ROWS:
                truncated = True
                break
            paths.update(missing)
        compact = self.navigation_mode.get() == "紧凑目录"
        self.directory_tree.delete(*self.directory_tree.get_children())
        self.directory_tree.configure(
            show="headings" if compact else "tree headings",
            displaycolumns=("compact",) if compact else (),
            style="CompactNav.Treeview" if compact else "Treeview",
        )
        self.directory_tree.insert("", "end", iid="nav:", text="全部目录", values=("全部目录",), open=True)
        if compact:
            self._insert_compact_navigation(paths)
        else:
            for directory in sorted(paths - {""}, key=str.casefold):
                parent = directory.rpartition("/")[0]
                self.directory_tree.insert("nav:" + parent, "end", iid="nav:" + directory,
                                           text=directory.rsplit("/", 1)[-1])
        heading = "目录导航（已达显示上限）" if truncated else "目录导航（上方可搜索）"
        self.directory_tree.heading("compact" if compact else "#0", text=heading)
        selected = "nav:" + self.directory_scope
        if self.directory_tree.exists(selected):
            self.directory_tree.selection_set(selected)
            self.directory_tree.focus(selected)
        self._apply_tree_depth(tree=self.directory_tree)
        if self.directory_tree.exists(selected):
            self.directory_tree.see(selected)

    def _insert_compact_navigation(self, paths):
        limit = self._depth_limit()
        searching = bool(self.directory_search.get().strip())
        children = {}
        for directory in sorted(paths - {""}, key=str.casefold):
            if limit is not None and not searching and len(directory.split("/")) > limit:
                continue
            parent = directory.rpartition("/")[0]
            children.setdefault(parent, []).append(directory)
        pending = []
        roots = children.get("", [])
        for index in range(len(roots) - 1, -1, -1):
            pending.append((roots[index], "", index == len(roots) - 1))
        # 紧凑模式按行展示，层级用线条表示，目录定位仍使用完整路径 ID。
        while pending:
            directory, prefix, last = pending.pop()
            branch = "└─ " if last else "├─ "
            label = prefix + branch + directory.rsplit("/", 1)[-1]
            self.directory_tree.insert("", "end", iid="nav:" + directory, values=(label,))
            descendants = children.get(directory, [])
            child_prefix = prefix + ("   " if last else "│  ")
            for index in range(len(descendants) - 1, -1, -1):
                pending.append((descendants[index], child_prefix, index == len(descendants) - 1))

    def _select_directory(self, _event=None):
        selection = self.directory_tree.selection()
        if not selection:
            return
        directory = selection[0].removeprefix("nav:")
        if directory == self.directory_scope:
            return
        self.directory_scope = directory
        self.current_directory.set(directory or "全部目录")
        self._render_rows()

    def _show_all_directories(self):
        self.directory_scope = ""
        self.current_directory.set("全部目录")
        self.directory_tree.selection_set("nav:")
        self.directory_tree.see("nav:")
        self._render_rows()

    def _apply_tree_depth(self, _event=None, tree=None):
        limit = self._depth_limit()
        trees = (tree,) if tree is not None else (self.directory_tree, self.tree)
        compact = self.navigation_mode.get() == "紧凑目录"
        if tree is None and compact:
            self._rebuild_directory_navigation()
            trees = (self.tree,)
        for tree in trees:
            if tree is self.directory_tree and compact:
                continue
            scope_depth = (len(self.directory_scope.split("/"))
                           if tree is self.tree and self.directory_scope else 0)
            searching = (bool(self.directory_search.get().strip()) if tree is self.directory_tree
                         else bool(self.search_var.get().strip()) or self.filter_var.get() != "全部")
            for iid in self._tree_nodes(tree):
                if iid.isdecimal():
                    continue
                path = iid.partition(":")[2]
                depth = len(path.split("/")) - scope_depth if path else 0
                tree.item(iid, open=limit is None or searching or depth < limit)
        # 选中的深层目录始终可见，即使导航层级已收起其余分支。
        if self.directory_tree in trees:
            for selected in self.directory_tree.selection():
                parent = self.directory_tree.parent(selected)
                while parent:
                    self.directory_tree.item(parent, open=True)
                    parent = self.directory_tree.parent(parent)

    def _tree_nodes(self, tree=None):
        # 遍历所有已筛选节点，折叠状态只影响显示，不影响批量勾选。
        tree = self.tree if tree is None else tree
        pending = list(reversed(tree.get_children("")))
        while pending:
            iid = pending.pop()
            yield iid
            pending.extend(reversed(tree.get_children(iid)))

    def _render_rows(self):
        if self._filter_after is not None:
            self.after_cancel(self._filter_after)
            self._filter_after = None
        status = self.filter_var.get()
        query = self.search_var.get().casefold().strip()
        self.tree.delete(*self.tree.get_children())
        directories = {}
        count = 0
        node_count = 0
        scope = self.directory_scope
        scope_depth = len(scope.split("/")) if scope else 0
        for idx, row in enumerate(self.diff_records):
            if status != "全部" and row["status"] != status:
                continue
            if query and query not in row["path"].casefold():
                continue
            path = row["path"].removeprefix("./").rstrip("/")
            if scope and path != scope and not path.startswith(scope + "/"):
                continue
            parts = path.split("/") if path and path != "." else []
            is_directory = row["status"] == "目录" or row["path"].endswith("/")
            parents = parts if is_directory else parts[:-1]
            paths = [scope] + ["/".join(parents[:depth]) for depth in range(scope_depth + 1, len(parents) + 1)]
            missing = sum(directory not in directories for directory in paths)
            # 把为层级展示补出的父目录也算入上限，避免深层路径放大界面节点数量。
            if node_count + missing + (not is_directory) > MAX_TABLE_ROWS:
                break
            parent = ""
            for directory in paths:
                if directory not in directories:
                    iid = "dir:" + directory
                    self.tree.insert(
                        parent, "end", iid=iid,
                        text=directory.rsplit("/", 1)[-1] or "同步目录",
                        values=("—", "目录", "", directory or ".", "", 0),
                        open=directory == scope,
                        tags=("目录",),
                    )
                    directories[directory] = iid
                    node_count += 1
                parent = directories[directory]
            checked = ("☑" if idx in self.checked_rows else "☐") if selected_file_path(row) else "—"
            values = (checked, row["status"], bytes_label(row["bytes"]), row["path"], row["code"], row["bytes"])
            if is_directory:
                # 实际目录差异复用已有的层级节点，保留它的 rsync 属性与删除标识。
                self.tree.item(parent, values=values, tags=(row["status"],))
            else:
                self.tree.insert(parent, "end", iid=str(idx), text=parts[-1] if parts else row["path"],
                                 values=values, tags=(row["status"],))
                node_count += 1
            count += 1
        column, reverse = getattr(self, "_sort_state", ("path", False))
        self._sort_by(column, reverse)
        self._refresh_tree_checks()
        # 选择目录只更新右侧，保留左侧导航中用户手动设置的折叠状态。
        self._apply_tree_depth(tree=self.tree)
        if self.diff_records:
            self.status.set(
                f"当前目录树显示 {count} 项差异，共 {node_count} 个节点（最多 {MAX_TABLE_ROWS} 个）；"
                f"全部预览 {len(self.diff_records)} 项。"
            )

    def _sort_by(self, column, reverse=None):
        if reverse is None:
            previous_column, previous_reverse = getattr(self, "_sort_state", (None, False))
            reverse = not previous_reverse if previous_column == column else False

        def key(iid):
            value = self.tree.set(iid, "bytes_raw" if column == "size" else column)
            return int(value or 0) if column == "size" else value.casefold()

        # 只调整同一父目录中的顺序，让排序后的路径仍保持层级关系。
        for parent in ["", *self._tree_nodes()]:
            children = self.tree.get_children(parent)
            directories = sorted((iid for iid in children if not iid.isdecimal()), key=key, reverse=reverse)
            files = sorted((iid for iid in children if iid.isdecimal()), key=key, reverse=reverse)
            for index, iid in enumerate(directories + files):
                self.tree.move(iid, parent, index)
        self._sort_state = (column, reverse)

    def cancel(self):
        if not self.running:
            return
        if self.batch is not None:
            self.batch.cancelled = True
        self.runner.cancel()
        self._log("已请求停止任务...")

    def destroy(self):
        for event_id in (self._drain_after_id, self._filter_after, self._nav_after):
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
