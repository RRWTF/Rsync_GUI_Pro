"""Layout regressions; run with a desktop session (macOS uses native Aqua)."""

import unittest
from tkinter import ttk
from unittest.mock import patch

from rsync_gui import profiles
from rsync_gui.app import SyncApp
from rsync_gui.endpoints import EndpointDialog
from rsync_gui.excludes import ExcludeDialog


class LayoutTests(unittest.TestCase):
    def setUp(self):
        with patch.object(profiles, 'load_profiles', return_value=(
            {'布局测试': profiles.DEFAULT_PROFILE.copy()}, '布局测试', False
        )), patch.object(profiles, 'load_navigation_mode', return_value='树形目录'):
            self.app = SyncApp()
        self.addCleanup(self.app.destroy)
        self.app.update()

    def assert_inside(self, widget, parent):
        self.assertTrue(widget.winfo_ismapped(), str(widget))
        x = widget.winfo_rootx() - parent.winfo_rootx()
        y = widget.winfo_rooty() - parent.winfo_rooty()
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + widget.winfo_width(), parent.winfo_width())
        self.assertLessEqual(y + widget.winfo_height(), parent.winfo_height())

    def test_main_controls_and_file_area_fit_supported_window_sizes(self):
        self.assertEqual([button["text"] for button in self.app.manage_buttons],
                         ["新建", "复制", "重命名", "删除", "保存任务", "导入/导出"])
        for size in ('830x630', '1024x720', '1180x800'):
            with self.subTest(size=size):
                self.app.geometry(size)
                self.app.update()
                widths = [button.winfo_width() for button in self.app.manage_buttons[:5]]
                self.assertLessEqual(max(widths) - min(widths), 1)
                for widget in [self.app.profile_combo, self.app.source_combo, self.app.target_combo,
                               self.app.omit_dir_times_check, self.app.settings_button, self.app.preview_btn, self.app.sync_btn,
                               self.app.selective_btn, self.app.progress, *self.app.manage_buttons]:
                    self.assert_inside(widget, self.app)
                    if not isinstance(widget, ttk.Combobox):
                        self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth() - 2)
                    else:
                        self.assertGreaterEqual(widget.winfo_width(), 160)
                self.assertGreaterEqual(self.app.tree.winfo_height(), 100)
                self.assert_inside(self.app.tree, self.app)
                if self.app.is_macos:
                    left = self.app.preview_btn.winfo_rootx()
                    tabs = self.app.tabs
                    self.assertEqual(tabs.index(f"@{left - tabs.winfo_rootx()},12"), 0)
                    for widget in (self.app.select_visible_btn, self.app.directory_tree, self.app.progress):
                        self.assertEqual(widget.winfo_rootx(), left)

    def test_long_paths_do_not_displace_actions_or_file_area(self):
        self.app.geometry('830x630')
        self.app.source_dir.set('/Users/demo/' + 'long-project-name/' * 30)
        self.app.target_dir.set('/srv/' + 'long-project-name/' * 30)
        self.app.update()
        self.assert_inside(self.app.preview_btn, self.app)
        self.assertGreaterEqual(self.app.tree.winfo_height(), 100)
        self.assertLessEqual(self.app.route_label.winfo_height(), 60)

    def test_settings_scroll_keeps_save_visible_and_does_not_steal_editor_wheel(self):
        self.app.geometry('830x630')
        for i in range(10):
            self.app.endpoints[str(i)] = dict(self.app.endpoints[self.app.target_id], id=str(i), name=f"服务器 {i}")
        self.app._refresh_endpoint_choices()
        self.app._show_settings()
        self.app.update()
        canvas = self.app.settings_canvas
        save = next(w for w in self.app.config_widgets
                    if isinstance(w, ttk.Button) and w.cget('text') == '保存任务并返回预览')
        self.assert_inside(save, self.app)
        self.assertGreater(canvas.bbox('all')[3], canvas.winfo_height())
        canvas.yview_moveto(0)
        delta = -3 if self.app.is_macos else -120
        canvas.event_generate('<MouseWheel>', delta=delta)
        self.app.update()
        self.assertGreater(canvas.yview()[0], 0)
        before = canvas.yview()
        self.app.rule_groups.canvas.event_generate('<MouseWheel>', delta=delta)
        self.app.update()
        self.assertEqual(canvas.yview(), before)

    def test_task_menu_and_comparison_obey_running_state(self):
        self.app._set_running(True)
        for widget in [*self.app.manage_buttons, self.app.compare_combo]:
            self.assertEqual(str(widget['state']), 'disabled')
        self.app._set_running(False)
        self.assertEqual(str(self.app.compare_combo['state']), 'readonly')
        for widget in self.app.manage_buttons:
            self.assertEqual(str(widget['state']), 'normal')

    def test_native_tree_rows_fit_text_and_compact_navigation(self):
        style = ttk.Style(self.app)
        self.assertGreaterEqual(int(style.lookup('Treeview', 'rowheight')),
                                self.app.body_font.metrics('linespace') + 8)
        self.assertGreaterEqual(int(style.lookup('CompactNav.Treeview', 'rowheight')),
                                self.app.mono_font.metrics('linespace') + 8)
        if self.app.is_macos:
            self.assertEqual(style.theme_use(), 'aqua')

    def test_edit_dialogs_open_and_keep_actions_visible(self):
        observed = []

        def inspect_dialog():
            dialog = next(w for w in self.app.winfo_children()
                          if isinstance(w, (EndpointDialog, ExcludeDialog)))
            try:
                dialog.update_idletasks()
                buttons = [w for frame in dialog.winfo_children() for w in frame.winfo_children()
                           if isinstance(w, ttk.Button)]
                self.assertGreaterEqual(len(buttons), 2)
                for button in buttons:
                    self.assert_inside(button, dialog)
                observed.append(type(dialog).__name__)
            finally:
                dialog.cancel()

        for dialog_type in (EndpointDialog, ExcludeDialog):
            self.app.after(100, inspect_dialog)
            if dialog_type is EndpointDialog:
                dialog_type(self.app, self.app.endpoints[self.app.target_id], set())
            else:
                dialog_type(self.app, '*.tmp')
        self.assertEqual(observed, ['EndpointDialog', 'ExcludeDialog'])


if __name__ == '__main__':
    unittest.main()
