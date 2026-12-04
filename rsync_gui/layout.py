"""构建 Tk 主窗口、差异表、日志页和任务设置页。"""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext, ttk

from .diff import STATUS_ALL
from .profiles import COMPARE_LABELS, COMPARE_VALUES


def build_window(app):
    """! @brief 将控件和回调装配到主窗口，供界面控制器更新控件状态。"""
    root = ttk.Frame(app, padding=12)
    root.pack(fill="both", expand=True)
    ttk.Label(root, text="Rsync GUI Pro", font=("Sans", 17, "bold")).pack(anchor="w")
    ttk.Label(root, text="日常同步工作台 · SSH 连接 / 目录 / 排除规则只需配置一次", foreground="#555").pack(
        anchor="w", pady=(0, 7)
    )

    # Keep the selected task, direction and essential safety controls in sight.
    top = ttk.Frame(root)
    top.pack(fill="x", pady=(2, 6))
    ttk.Label(top, text="同步任务").pack(side="left", padx=(0, 8))
    app.profile_combo = ttk.Combobox(top, textvariable=app.profile_var, state="readonly", width=24)
    app.profile_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
    app.profile_combo.bind("<<ComboboxSelected>>", app._switch_profile)
    app.manage_buttons = []
    for label, command in [
        ("新建", app._new_profile),
        ("复制", app._copy_profile),
        ("重命名", app._rename_profile),
        ("删除", app._delete_profile),
        ("保存任务", app._save_profile),
    ]:
        b = ttk.Button(top, text=label, command=command)
        b.pack(side="left", padx=(0, 4))
        app.manage_buttons.append(b)

    # Daily controls remain outside the settings tab. Switching direction
    # invalidates previous dry-run results so the target is never ambiguous.
    quick = ttk.LabelFrame(root, text="本次同步", padding=(10, 7))
    quick.pack(fill="x", pady=(0, 5))
    directions = ttk.Frame(quick)
    directions.pack(fill="x")
    app.direction_radios = []
    for label, value in [
        ("↑ 本地 → 远程", "upload"),
        ("↓ 远程 → 本地", "download"),
        ("远程 → 远程", "remote"),
    ]:
        btn = ttk.Radiobutton(directions, text=label, variable=app.vars["direction"], value=value)
        btn.pack(side="left", padx=(0, 12))
        app.direction_radios.append(btn)
    app.settings_button = ttk.Button(directions, text="⚙ 编辑任务设置", command=app._show_settings)
    app.settings_button.pack(side="right")
    app.remote_controls = ttk.Frame(quick)
    for label, value in [("A → B", False), ("B → A", True)]:
        button = ttk.Radiobutton(app.remote_controls, text=label, variable=app.vars["remote_reverse"], value=value)
        button.pack(side="left", padx=(0, 12))
        app.config_widgets.append(button)
    for label, value in [("经本机跳转", "bridge"), ("两端直连", "direct")]:
        button = ttk.Radiobutton(app.remote_controls, text=label, variable=app.vars["remote_route"], value=value)
        button.pack(side="left", padx=(0, 12))
        app.config_widgets.append(button)
    # Secondary row: safety switch followed immediately by file-comparison mode.
    # This wraps the controls intentionally so the chooser remains usable at 830px.
    comparison_controls = ttk.Frame(quick)
    comparison_controls.pack(fill="x", pady=(4, 0))
    app.delete_check = ttk.Checkbutton(
        comparison_controls, text="删除目标多余文件（危险）", variable=app.vars["use_delete"]
    )
    app.delete_check.pack(side="left", padx=(0, 11))
    ttk.Label(comparison_controls, text="比较：").pack(side="left", padx=(0, 4))
    app.compare_choice = tk.StringVar(value=COMPARE_LABELS["quick"])
    app.compare_combo = ttk.Combobox(
        comparison_controls, textvariable=app.compare_choice, values=list(COMPARE_VALUES), state="readonly", width=19
    )
    app.compare_combo.pack(side="left", padx=(0, 8))
    app.compare_combo.bind("<<ComboboxSelected>>", app._choose_compare_mode)

    context = ttk.Frame(root, padding=(8, 5))
    context.pack(fill="x", pady=(0, 7))
    app.route_label = ttk.Label(
        context, textvariable=app.route_summary, justify="left", foreground="#334155", wraplength=1050
    )
    app.route_label.pack(fill="x", anchor="w")
    app.route_label.bind("<Configure>", lambda e: app.route_label.configure(wraplength=max(280, e.width - 20)))

    actions = ttk.Frame(root)
    actions.pack(fill="x", pady=(0, 7))
    app.preview_btn = ttk.Button(actions, text="① 预览差异", command=app.preview)
    app.preview_btn.pack(side="left", padx=(0, 8))
    app.sync_btn = ttk.Button(actions, text="② 同步全部差异", command=app.sync, state="disabled")
    app.sync_btn.pack(side="left", padx=(0, 8))
    app.cancel_btn = ttk.Button(actions, text="停止任务", command=app.cancel, state="disabled")
    app.cancel_btn.pack(side="left", padx=(0, 8))
    ttk.Button(actions, text="导出差异 CSV", command=app._export_csv).pack(side="right")
    app.progress = ttk.Progressbar(actions, mode="determinate", variable=app.pct, maximum=100, length=150)
    app.progress.pack(side="right", padx=(8, 16))

    tabs = ttk.Notebook(root)
    tabs.pack(fill="both", expand=True, pady=(0, 4))
    app.diff_tab = ttk.Frame(tabs, padding=6)
    log_tab = ttk.Frame(tabs, padding=6)
    app.settings_tab = ttk.Frame(tabs, padding=10)
    tabs.add(app.diff_tab, text="文件差异列表")
    tabs.add(log_tab, text="执行日志")
    tabs.add(app.settings_tab, text="任务设置")
    app.tabs = tabs

    _build_diff_tab(app)
    _build_log_tab(app, log_tab)
    _build_settings_tab(app)
    ttk.Label(root, textvariable=app.status).pack(anchor="w", pady=(4, 0))


def _build_diff_tab(app):
    filters_bar = ttk.Frame(app.diff_tab)
    filters_bar.pack(fill="x", pady=(0, 4))
    ttk.Label(filters_bar, text="状态").pack(side="left", padx=(0, 4))
    ttk.Combobox(filters_bar, textvariable=app.filter_var, values=STATUS_ALL, state="readonly", width=8).pack(
        side="left"
    )
    ttk.Label(filters_bar, text="路径搜索").pack(side="left", padx=(12, 4))
    ttk.Entry(filters_bar, textvariable=app.search_var).pack(side="left", fill="x", expand=True)
    selection_bar = ttk.Frame(app.diff_tab)
    selection_bar.pack(fill="x", pady=(1, 4))
    app.select_visible_btn = ttk.Button(
        selection_bar, text="勾选当前筛选", command=app._check_visible, state="disabled"
    )
    app.select_visible_btn.pack(side="left", padx=(0, 5))
    app.clear_checked_btn = ttk.Button(selection_bar, text="清空勾选", command=app._clear_checked, state="disabled")
    app.clear_checked_btn.pack(side="left", padx=(0, 9))
    app.selective_btn = ttk.Button(selection_bar, text="仅同步已勾选文件", command=app.sync_selected, state="disabled")
    app.selective_btn.pack(side="left", padx=(0, 10))
    ttk.Label(selection_bar, textvariable=app.selection_summary, foreground="#334155").pack(side="left")
    ttk.Label(app.diff_tab, textvariable=app.summary, foreground="#555").pack(anchor="w", pady=(0, 4))
    tree_area = ttk.Frame(app.diff_tab)
    tree_area.pack(fill="both", expand=True)
    tree_area.columnconfigure(0, weight=1)
    tree_area.rowconfigure(0, weight=1)
    app.tree = ttk.Treeview(
        tree_area,
        columns=("checked", "status", "size", "path", "code", "bytes_raw"),
        displaycolumns=("checked", "status", "size", "code"),
        show="tree headings",
        selectmode="browse",
    )
    app.tree.heading("#0", text="目录 / 文件", command=lambda: app._sort_by("path"))
    app.tree.column("#0", width=480, minwidth=180, stretch=True)
    for key, title, width, anchor in [
        ("checked", "勾选", 53, "center"),
        ("status", "操作", 76, "center"),
        ("size", "大小", 100, "e"),
        ("code", "rsync 标识", 128, "center"),
    ]:
        app.tree.heading(key, text=title, command=lambda c=key: app._sort_by(c))
        app.tree.column(key, width=width, minwidth=50, anchor=anchor, stretch=False)
    for status, color in [
        ("删除", "#b91c1c"),
        ("新增", "#167c3e"),
        ("更新", "#165bb5"),
        ("目录", "#995600"),
        ("属性", "#7b3bb2"),
    ]:
        app.tree.tag_configure(status, foreground=color)
    app.tree.grid(row=0, column=0, sticky="nsew")
    sy = ttk.Scrollbar(tree_area, orient="vertical", command=app.tree.yview)
    sx = ttk.Scrollbar(tree_area, orient="horizontal", command=app.tree.xview)
    sy.grid(row=0, column=1, sticky="ns")
    sx.grid(row=1, column=0, sticky="ew")
    app.tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
    app.tree.bind("<Button-1>", app._click_diff_row)
    app.tree.bind("<space>", app._space_diff_row)
    ttk.Label(
        app.diff_tab,
        text="点击目录名展开/折叠，点击目录勾选框选择其全部文件差异（含筛选隐藏项）；◩ 表示部分选中。",
        foreground="#666",
        wraplength=1000,
    ).pack(anchor="w", pady=4)


def _build_log_tab(app, log_tab):
    log_actions = ttk.Frame(log_tab)
    log_actions.pack(fill="x")
    ttk.Button(log_actions, text="保存当前日志", command=app._export_log).pack(side="right", padx=4)
    ttk.Button(log_actions, text="清空窗口日志", command=app._clear_log).pack(side="right", padx=4)
    app.output = scrolledtext.ScrolledText(log_tab, state="disabled", font=("Monospace", 10), height=10)
    app.output.pack(fill="both", expand=True, pady=4)


def _build_settings_tab(app):
    # Infrequently changed configuration has its own tab, freeing the
    # entire main area for the useful diff table during daily operation.
    # Scroll the settings area on smaller displays; the Save action remains
    # visible at the bottom even when the form is taller than the window.
    ttk.Label(
        app.settings_tab, text="仅首次连接或修改项目时需要设置；完成后点击“保存任务并返回预览”。", foreground="#555"
    ).pack(anchor="w", pady=(0, 7))
    config_actions = ttk.Frame(app.settings_tab)
    config_actions.pack(side="bottom", fill="x")
    settings_scroll = ttk.Frame(app.settings_tab)
    settings_scroll.pack(fill="both", expand=True, pady=(0, 6))
    canvas_bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
    settings_canvas = tk.Canvas(settings_scroll, background=canvas_bg, borderwidth=0, highlightthickness=0)
    settings_scrollbar = ttk.Scrollbar(settings_scroll, orient="vertical", command=settings_canvas.yview)
    settings_canvas.configure(yscrollcommand=settings_scrollbar.set)
    settings_canvas.pack(side="left", fill="both", expand=True)
    settings_scrollbar.pack(side="right", fill="y")
    settings_body = ttk.Frame(settings_canvas)
    settings_window = settings_canvas.create_window((0, 0), window=settings_body, anchor="nw")
    settings_body.bind("<Configure>", lambda _e: settings_canvas.configure(scrollregion=settings_canvas.bbox("all")))
    settings_canvas.bind("<Configure>", lambda e: settings_canvas.itemconfigure(settings_window, width=e.width))
    app.settings_canvas = settings_canvas

    conn = ttk.LabelFrame(settings_body, text="SSH 连接（远程互传时为服务器 A）", padding=8)
    conn.pack(fill="x", pady=(0, 8))
    for c in (1, 3):
        conn.columnconfigure(c, weight=1)
    ttk.Label(conn, text="服务器 / SSH 别名").grid(row=0, column=0, sticky="w", padx=4, pady=3)
    app.host_combo = ttk.Combobox(conn, textvariable=app.vars["host"], postcommand=app._refresh_ssh_aliases)
    app.host_combo.grid(row=0, column=1, sticky="ew", padx=4)
    app.host_combo.bind("<<ComboboxSelected>>", app._choose_ssh_alias)
    app.config_widgets.append(app.host_combo)
    _connection_field(app, conn, "SSH 用户", "user", 0, 2)
    _connection_field(app, conn, "SSH 端口", "port", 1, 0)
    ttk.Label(conn, text="密码（不保存）").grid(row=1, column=2, sticky="w", padx=4, pady=3)
    pwd_entry = ttk.Entry(conn, textvariable=app.password, show="*")
    pwd_entry.grid(row=1, column=3, sticky="ew", padx=4)
    app.config_widgets.append(pwd_entry)
    ttk.Label(conn, text="私钥文件（可选）").grid(row=2, column=0, sticky="w", padx=4, pady=3)
    key_entry = ttk.Entry(conn, textvariable=app.vars["key_file"])
    key_entry.grid(row=2, column=1, columnspan=2, sticky="ew", padx=4)
    app.config_widgets.append(key_entry)
    key_btn = ttk.Button(conn, text="选择私钥", command=app._browse_key)
    key_btn.grid(row=2, column=3, sticky="w", padx=4)
    app.config_widgets.append(key_btn)
    ttk.Label(conn, text="跳板机（可选）").grid(row=3, column=0, sticky="w", padx=4, pady=3)
    app.jump_combo = ttk.Combobox(conn, textvariable=app.vars["jump_host"], postcommand=app._refresh_ssh_aliases)
    app.jump_combo.grid(row=3, column=1, sticky="ew", padx=4)
    app.config_widgets.append(app.jump_combo)
    ttk.Label(conn, text="例如 jump 或 ops@bastion:2222，多台用逗号分隔。", foreground="#666").grid(
        row=3, column=2, columnspan=2, sticky="w", padx=4
    )
    ttk.Label(
        conn,
        text="可从下拉框选择 ~/.ssh/config 的别名。用户、端口、私钥和跳板机留空时继承 SSH 配置。",
        foreground="#666",
    ).grid(row=4, column=0, columnspan=4, sticky="w", padx=4)

    app.destination_frame = ttk.LabelFrame(settings_body, text="服务器 B（远程互传）", padding=8)
    dest = app.destination_frame
    for column in (1, 3):
        dest.columnconfigure(column, weight=1)
    ttk.Label(dest, text="地址 / SSH 别名").grid(row=0, column=0, sticky="w", padx=4)
    app.dest_host_combo = ttk.Combobox(dest, textvariable=app.vars["dest_host"], postcommand=app._refresh_ssh_aliases)
    app.dest_host_combo.grid(row=0, column=1, sticky="ew", padx=4)
    app.dest_host_combo.bind("<<ComboboxSelected>>", app._choose_dest_alias)
    app.config_widgets.append(app.dest_host_combo)
    _connection_field(app, dest, "SSH 用户", "dest_user", 0, 2)
    _connection_field(app, dest, "SSH 端口", "dest_port", 1, 0)
    _connection_field(app, dest, "私钥文件（可选）", "dest_key_file", 2, 0)
    ttk.Label(dest, text="跳板机（可选）").grid(row=2, column=2, sticky="w", padx=4, pady=3)
    app.dest_jump_combo = ttk.Combobox(
        dest, textvariable=app.vars["dest_jump_host"], postcommand=app._refresh_ssh_aliases
    )
    app.dest_jump_combo.grid(row=2, column=3, sticky="ew", padx=4)
    app.config_widgets.append(app.dest_jump_combo)
    ttk.Label(dest, text="密码（不保存）").grid(row=3, column=0, sticky="w", padx=4)
    password_entry = ttk.Entry(dest, textvariable=app.dest_password, show="*")
    password_entry.grid(row=3, column=1, sticky="ew", padx=4)
    app.config_widgets.append(password_entry)
    ttk.Label(
        dest,
        text="经本机跳转时，两端均使用本机 SSH 配置和认证。两端直连时，目标连接使用源服务器的 SSH 配置。",
        foreground="#666",
        wraplength=700,
    ).grid(row=4, column=0, columnspan=4, sticky="w", padx=4)

    paths = ttk.LabelFrame(settings_body, text="同步目录", padding=8)
    app.paths_frame = paths
    paths.pack(fill="x", pady=(0, 8))
    paths.columnconfigure(1, weight=1)
    local_label = ttk.Label(paths, text="本地目录")
    local_label.grid(row=0, column=0, sticky="w", padx=4, pady=3)
    local_entry = ttk.Entry(paths, textvariable=app.vars["local_dir"])
    local_entry.grid(row=0, column=1, sticky="ew", padx=4)
    app.config_widgets.append(local_entry)
    local_btn = ttk.Button(paths, text="浏览", command=app._browse_local)
    local_btn.grid(row=0, column=2, padx=4)
    app.config_widgets.append(local_btn)
    app.local_path_widgets = [local_label, local_entry, local_btn]
    app.remote_path_label = ttk.Label(paths, text="远程目录")
    app.remote_path_label.grid(row=1, column=0, sticky="w", padx=4, pady=3)
    remote_entry = ttk.Entry(paths, textvariable=app.vars["remote_dir"])
    remote_entry.grid(row=1, column=1, sticky="ew", padx=4)
    app.config_widgets.append(remote_entry)
    ttk.Label(paths, text="例如 /root/hil-serl", foreground="#777").grid(row=1, column=2, padx=4)
    dest_label = ttk.Label(paths, text="服务器 B 目录")
    dest_label.grid(row=2, column=0, sticky="w", padx=4, pady=3)
    dest_entry = ttk.Entry(paths, textvariable=app.vars["dest_dir"])
    dest_entry.grid(row=2, column=1, sticky="ew", padx=4)
    app.config_widgets.append(dest_entry)
    app.dest_path_widgets = [dest_label, dest_entry]

    filters = ttk.LabelFrame(settings_body, text="排除规则（每行一个 rsync 模式；# 开头为注释）", padding=8)
    filters.pack(fill="x", pady=(0, 8))
    app.exclude_text = scrolledtext.ScrolledText(filters, height=7, font=("Monospace", 10), undo=True)
    app.exclude_text.pack(fill="both", expand=True)
    app.exclude_text.bind("<<Modified>>", app._changed_excludes)
    app.config_widgets.append(app.exclude_text)

    save_back_btn = ttk.Button(config_actions, text="保存任务并返回预览", command=app._save_and_return)
    save_back_btn.pack(side="right", padx=(8, 0))
    app.config_widgets.append(save_back_btn)
    ttk.Button(config_actions, text="返回差异列表", command=lambda: app.tabs.select(app.diff_tab)).pack(side="right")


def _connection_field(app, frame, label, var, row, col):
    ttk.Label(frame, text=label).grid(row=row, column=col, sticky="w", padx=4, pady=3)
    entry = ttk.Entry(frame, textvariable=app.vars[var])
    entry.grid(row=row, column=col + 1, sticky="ew", padx=4)
    app.config_widgets.append(entry)
