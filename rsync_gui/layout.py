"""构建 Tk 主窗口、差异表、日志页和任务设置页。"""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext, ttk

from .appearance import bind_settings_scroll, style_editor, wrapping_label
from .batch import choose_targets
from .diff import STATUS_ALL
from .rule_groups import RuleGroups
from .profiles import COMPARE_LABELS, COMPARE_VALUES, NAVIGATION_MODES


def build_window(app):
    """! @brief 将控件和回调装配到主窗口，供界面控制器更新控件状态。"""
    root = ttk.Frame(app, padding=(16, 12) if app.is_macos else 12)
    root.pack(fill="both", expand=True)
    ttk.Label(root, text="Rsync GUI Pro", style="Title.TLabel").pack(anchor="w", pady=(0, 4))
    top = ttk.Frame(root)
    top.pack(fill="x", pady=(0, 6))
    top.columnconfigure(1, weight=1)
    ttk.Label(top, text="任务").grid(row=0, column=0, padx=(0, 8))
    app.profile_combo = ttk.Combobox(top, textvariable=app.profile_var, state="readonly", width=24)
    app.profile_combo.grid(row=0, column=1, sticky="ew", padx=(0, 10))
    app.profile_combo.bind("<<ComboboxSelected>>", app._switch_profile)
    app.manage_buttons = []
    for label, command in [
        ("新建", app._new_profile),
        ("复制", app._copy_profile),
        ("重命名", app._rename_profile),
        ("删除", app._delete_profile),
        ("保存任务", app._save_profile),
    ]:
        button = ttk.Button(top, text=label, command=command, width=0)
        column = 2 + len(app.manage_buttons)
        top.columnconfigure(column, uniform="task_buttons")
        button.grid(row=0, column=column, sticky="ew", padx=(4, 0))
        app.manage_buttons.append(button)

    transfer = ttk.Menubutton(top, text="导入/导出")
    menu = tk.Menu(transfer, tearoff=False)
    menu.add_command(label="导入任务…", command=app._import_task)
    menu.add_command(label="导出任务…", command=app._export_task)
    transfer.configure(menu=menu)
    transfer.grid(row=0, column=2 + len(app.manage_buttons), padx=(4, 0))
    app.manage_buttons.append(transfer)

    # Daily controls remain outside the settings tab. Switching direction
    # invalidates previous dry-run results so the target is never ambiguous.
    quick = ttk.LabelFrame(root, text="本次同步", padding=(12, 8) if app.is_macos else (10, 7))
    quick.pack(fill="x", pady=(0, 5))
    directions = ttk.Frame(quick)
    directions.pack(fill="x")
    for column in (1, 4):
        directions.columnconfigure(column, weight=1, uniform="endpoint")
    ttk.Label(directions, text="源端").grid(row=0, column=0, padx=(0, 6))
    app.source_combo = ttk.Combobox(
        directions, textvariable=app.source_choice, state="readonly", width=20)
    app.source_combo.grid(row=0, column=1, sticky="ew")
    app.source_combo.bind("<<ComboboxSelected>>", app._select_source)
    swap_button = ttk.Button(directions, text="⇄ 交换", command=app._swap_endpoints)
    swap_button.grid(row=0, column=2, padx=8)
    ttk.Label(directions, text="目标端").grid(row=0, column=3, padx=(0, 6))
    app.swap_button = swap_button
    app.target_combo = ttk.Button(
        directions, textvariable=app.target_choice, command=lambda: choose_targets(app), width=12)
    app.target_combo.grid(row=0, column=4, sticky="ew")

    def directory_row(column, variable, *, target):
        ttk.Label(directions, text="目录").grid(row=1, column=column - 1, padx=(0, 6), pady=(6, 0))
        row = ttk.Frame(directions)
        row.grid(row=1, column=column, sticky="ew", pady=(6, 0))
        entry = ttk.Entry(row, textvariable=variable, width=12)
        entry.pack(side="left", fill="x", expand=True)
        browse = ttk.Button(row, text="浏览", command=lambda: app._browse_directory(target=target))
        browse.pack(side="left", padx=(6, 0))
        app.config_widgets.extend([entry, browse])
        return entry, browse

    app.config_widgets.extend([app.source_combo, app.target_combo, swap_button])
    directory_row(1, app.source_dir, target=False)
    app.target_entry, app.target_browse = directory_row(4, app.target_dir, target=True)
    app.remote_controls = ttk.Frame(quick)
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
    app.omit_dir_times_check = ttk.Checkbutton(
        comparison_controls, text="忽略目录修改时间", variable=app.vars["omit_dir_times"]
    )
    app.omit_dir_times_check.pack(side="left")
    app.config_widgets.append(app.omit_dir_times_check)
    app.settings_button = ttk.Button(comparison_controls, text="管理端点 / 设置", command=app._show_settings)
    app.settings_button.pack(side="right")

    context = ttk.Frame(root, padding=(8, 5))
    context.pack(fill="x", pady=(0, 7))
    app.route_label = wrapping_label(
        context, textvariable=app.route_summary, justify="left", foreground=app.detail_color
    )
    app.route_label.pack(fill="x", anchor="w")

    actions = ttk.Frame(root)
    actions.pack(fill="x", pady=(0, 7))
    app.preview_btn = ttk.Button(actions, text="① 预览差异", command=app.preview)
    app.preview_btn.pack(side="left", padx=(0, 8))
    app.sync_btn = ttk.Button(actions, text="② 同步全部差异", command=app.sync, state="disabled")
    app.sync_btn.pack(side="left", padx=(0, 8))
    app.cancel_btn = ttk.Button(actions, text="停止任务", command=app.cancel, state="disabled")
    app.cancel_btn.pack(side="left", padx=(0, 8))
    ttk.Button(actions, text="导出差异 CSV", command=app._export_csv).pack(side="right")

    footer = ttk.Frame(root)
    footer.pack(side="bottom", fill="x", pady=(4, 0))
    app.progress = ttk.Progressbar(footer, mode="determinate", variable=app.pct, maximum=100, length=150)
    app.progress.pack(side="left", padx=(0, 8))
    ttk.Label(footer, textvariable=app.progress_text).pack(side="left", padx=(0, 12))
    ttk.Label(footer, textvariable=app.status, width=1).pack(side="left", fill="x", expand=True)

    style = ttk.Style(app)
    style.configure("Workspace.TNotebook", tabposition="nw")
    if app.is_macos:
        # Aqua's client border and horizontal padding inset every page.
        style.layout("Workspace.TNotebook", [("Notebook.padding", {"sticky": "nswe"})])
        style.configure("Workspace.TNotebook", padding=(0, 8, 0, 17), tabmargins=(0, 0))
    tabs = ttk.Notebook(root, style="Workspace.TNotebook")
    tabs.pack(fill="both", expand=True, pady=(0, 4))
    app.diff_tab = ttk.Frame(tabs, padding=(0, 6) if app.is_macos else 6)
    log_tab = ttk.Frame(tabs, padding=6)
    app.settings_tab = ttk.Frame(tabs, padding=10)
    tabs.add(app.diff_tab, text="文件差异列表")
    tabs.add(log_tab, text="执行日志")
    tabs.add(app.settings_tab, text="任务设置")
    app.tabs = tabs

    _build_diff_tab(app)
    _build_log_tab(app, log_tab)
    _build_settings_tab(app)


def _build_diff_tab(app):
    filters_bar = ttk.Frame(app.diff_tab)
    filters_bar.pack(fill="x", pady=(0, 4))
    ttk.Label(filters_bar, text="状态").pack(side="left", padx=(0, 4))
    ttk.Combobox(filters_bar, textvariable=app.filter_var, values=STATUS_ALL, state="readonly", width=8).pack(
        side="left"
    )
    ttk.Label(filters_bar, text="路径搜索").pack(side="left", padx=(12, 4))
    ttk.Entry(filters_bar, textvariable=app.search_var).pack(side="left", fill="x", expand=True)
    ttk.Label(filters_bar, text="显示层级").pack(side="left", padx=(10, 4))
    app.depth_combo = ttk.Combobox(filters_bar, textvariable=app.depth_choice,
                                   values=("全部",), state="readonly", width=8)
    app.depth_combo.pack(side="left")
    app.depth_combo.bind("<<ComboboxSelected>>", app._apply_tree_depth)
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
    wrapping_label(selection_bar, textvariable=app.selection_summary, foreground=app.detail_color).pack(
        side="left", fill="x", expand=True)
    wrapping_label(app.diff_tab, textvariable=app.summary, style="Muted.TLabel").pack(fill="x", pady=(0, 4))
    browser = ttk.Panedwindow(app.diff_tab, orient="horizontal")
    browser.pack(fill="both", expand=True)
    navigation = ttk.Frame(browser, width=210)
    browser.add(navigation, weight=0)
    navigation.columnconfigure(0, weight=1)
    navigation.rowconfigure(2, weight=1)
    navigation_mode = ttk.Combobox(
        navigation, textvariable=app.navigation_mode, values=NAVIGATION_MODES, state="readonly", width=14,
    )
    navigation_mode.grid(row=0, column=0, columnspan=2, sticky="ew", padx=(0, 5), pady=(0, 4))
    navigation_mode.bind("<<ComboboxSelected>>", app._change_navigation_mode)
    ttk.Entry(navigation, textvariable=app.directory_search).grid(
        row=1, column=0, columnspan=2, sticky="ew", padx=(0, 5), pady=(0, 4))
    app.directory_tree = ttk.Treeview(
        navigation, columns=("compact",), displaycolumns=(), show="tree headings", selectmode="browse",
    )
    app.directory_tree.heading("#0", text="目录导航（上方可搜索）")
    app.directory_tree.column("#0", width=210, minwidth=120)
    app.directory_tree.column("compact", width=210, minwidth=120)
    app.directory_tree.grid(row=2, column=0, sticky="nsew")
    nav_scroll = ttk.Scrollbar(navigation, orient="vertical", command=app.directory_tree.yview)
    nav_scroll.grid(row=2, column=1, sticky="ns")
    app.directory_tree.configure(yscrollcommand=nav_scroll.set)
    app.directory_tree.bind("<<TreeviewSelect>>", app._select_directory)
    nav_horizontal = ttk.Scrollbar(navigation, orient="horizontal", command=app.directory_tree.xview)
    nav_horizontal.grid(row=3, column=0, sticky="ew")
    app.directory_tree.configure(xscrollcommand=nav_horizontal.set)
    content = ttk.Frame(browser, padding=(7, 0, 0, 0))
    browser.add(content, weight=1)
    location = ttk.Frame(content)
    location.pack(fill="x", pady=(0, 4))
    ttk.Button(location, text="全部目录", command=app._show_all_directories).pack(side="left", padx=(0, 6))
    ttk.Label(location, textvariable=app.current_directory, width=1).pack(side="left", fill="x", expand=True)
    tree_area = ttk.Frame(content)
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
    wrapping_label(
        app.diff_tab,
        text="点击目录名展开/折叠；勾选目录包含其全部文件差异（含隐藏项）；◩ 表示部分选中。",
        style="Muted.TLabel",
    ).pack(fill="x", pady=4)


def _build_log_tab(app, log_tab):
    log_actions = ttk.Frame(log_tab)
    log_actions.pack(fill="x")
    ttk.Button(log_actions, text="保存当前日志", command=app._export_log).pack(side="right", padx=4)
    ttk.Button(log_actions, text="清空窗口日志", command=app._clear_log).pack(side="right", padx=4)
    app.output = scrolledtext.ScrolledText(log_tab, state="disabled", font=app.mono_font, height=10)
    app.output.pack(fill="both", expand=True, pady=4)
    style_editor(app.output)


def _build_settings_tab(app):
    config_actions = ttk.Frame(app.settings_tab)
    config_actions.pack(side="bottom", fill="x")
    columns = ttk.Frame(app.settings_tab)
    columns.pack(fill="both", expand=True, pady=(0, 6))
    columns.rowconfigure(0, weight=1)
    columns.columnconfigure(0, weight=3, uniform="settings")
    columns.columnconfigure(1, weight=2, uniform="settings")

    endpoints = ttk.LabelFrame(columns, text="任务端点", padding=8)
    endpoints.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
    actions = ttk.Frame(endpoints)
    actions.pack(fill="x", pady=(0, 6))
    add = ttk.Button(actions, text="添加远程", command=app._add_endpoint)
    add.pack(side="left")
    app.config_widgets.append(add)
    ttk.Label(actions, text="密码仅在本次运行中保留。").pack(side="left", padx=(8, 0))
    settings_scroll = ttk.Frame(endpoints)
    settings_scroll.pack(fill="both", expand=True)
    canvas_bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
    settings_canvas = tk.Canvas(settings_scroll, width=1, height=1, background=canvas_bg, borderwidth=0, highlightthickness=0)
    settings_scrollbar = ttk.Scrollbar(settings_scroll, orient="vertical", command=settings_canvas.yview)
    settings_canvas.configure(yscrollcommand=settings_scrollbar.set)
    settings_canvas.pack(side="left", fill="both", expand=True)
    settings_scrollbar.pack(side="right", fill="y")
    settings_body = ttk.Frame(settings_canvas)
    settings_window = settings_canvas.create_window((0, 0), window=settings_body, anchor="nw")
    settings_body.bind("<Configure>", lambda _e: settings_canvas.configure(scrollregion=settings_canvas.bbox("all")))
    settings_canvas.bind("<Configure>", lambda e: settings_canvas.itemconfigure(settings_window, width=e.width))
    app.settings_canvas = settings_canvas
    settings_canvas.configure(yscrollincrement=12)
    bind_settings_scroll(app, settings_canvas)

    app.endpoint_rows = settings_body
    app.endpoint_rows.columnconfigure(1, weight=1)

    filters = ttk.LabelFrame(columns, text="排除规则", padding=8)
    filters.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
    filter_actions = ttk.Frame(filters)
    filter_actions.pack(fill="x", pady=(0, 6))
    ttk.Label(filter_actions, textvariable=app.exclude_summary, foreground=app.muted_color).pack(side="left")
    edit_filters = ttk.Button(filter_actions, text="文本编辑…", command=app._edit_excludes)
    edit_filters.pack(side="right")
    app.config_widgets.append(edit_filters)
    app.rule_groups = RuleGroups(filters, app)
    app.rule_groups.pack(fill="both", expand=True)

    save_back_btn = ttk.Button(config_actions, text="保存任务并返回预览", command=app._save_and_return)
    save_back_btn.pack(side="right", padx=(8, 0))
    app.config_widgets.append(save_back_btn)
    ttk.Button(config_actions, text="返回差异列表", command=lambda: app.tabs.select(app.diff_tab)).pack(side="right")


def refresh_endpoint_rows(app):
    """按端点 ID 绑定操作，避免依赖下拉框的当前选择。"""
    rows = app.endpoint_rows
    for child in rows.winfo_children():
        child.destroy()
    app.endpoint_labels = {}
    app.endpoint_buttons = {}
    for index, (key, endpoint) in enumerate(app.endpoints.items()):
        row = index * 2
        if index:
            ttk.Separator(rows).grid(row=row - 1, column=0, columnspan=5, sticky="ew", pady=4)
        role = "源端" if key == app.source_id else "目标端" if key in app.target_ids else "备用"
        ttk.Label(rows, text=role, width=5).grid(row=row, column=0, sticky="w")
        info = ttk.Label(rows, text=app._endpoint_description(endpoint), width=1, anchor="w", justify="left")
        info.grid(row=row, column=1, sticky="ew", padx=(0, 8))
        info.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 4)))
        app.endpoint_labels[key] = info
        edit = ttk.Button(rows, text="编辑", width=0, command=lambda k=key: app._edit_endpoint(k))
        edit.grid(row=row, column=2, padx=(0, 4))
        duplicate = ttk.Button(rows, text="复制", width=0, command=lambda k=key: app._add_endpoint(copy_from=k))
        duplicate.grid(row=row, column=3, padx=(0, 4))
        delete = ttk.Button(rows, text="删除", width=0, command=lambda k=key: app._delete_endpoint(k))
        delete.grid(row=row, column=4)
        app.endpoint_buttons[key] = (edit, duplicate, delete)
    app._update_endpoint_buttons()
