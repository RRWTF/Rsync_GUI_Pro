"""Grouped display must never sort the underlying rsync arguments."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rsync_gui import profiles
from rsync_gui.app import SyncApp
from rsync_gui.rule_groups import change_custom, DEFAULTS, grouped_rules, set_patterns, unique_rules


RULES = "# note\ndata10/\n*.log\n.env\n.git/\ndata2/\nnotes.txt\n**/temp/\n"


class GroupTests(unittest.TestCase):
    def test_grouping_and_text_order(self):
        groups = grouped_rules(RULES + "data2/\n")
        self.assertEqual(groups[1], ["data2/", "data10/"])
        self.assertEqual(groups[2], [".env", "notes.txt"])
        self.assertEqual(set(groups[3]), {"*.log", "**/temp/"})
        self.assertEqual(unique_rules(RULES + " data2/\n"), RULES)
        self.assertEqual(set_patterns(RULES, ["data2/"], True), RULES)
        self.assertEqual(set_patterns(RULES, ["data2/"], False), RULES.replace("data2/\n", ""))
        self.assertTrue(set_patterns(RULES, DEFAULTS, True).startswith(RULES))

    def test_custom_rules_toggle_and_round_trip(self):
        for index, pattern in enumerate(("data10/", ".env", "*.log"), start=1):
            with self.subTest(pattern=pattern):
                disabled = change_custom(RULES, pattern, False)
                self.assertNotIn(pattern, profiles.get_patterns(disabled))
                self.assertIn(pattern, grouped_rules(disabled)[index])
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "demo.json"
                    profiles.export_task(path, "demo", dict(profiles.DEFAULT_PROFILE, excludes=disabled))
                    loaded = profiles.read_task(path)[1]["excludes"]
                self.assertEqual(change_custom(loaded, pattern, True), RULES)
                self.assertNotIn(pattern, grouped_rules(change_custom(loaded, pattern, None))[index])

    def test_group_controls_and_portability(self):
        with patch.object(profiles, "load_profiles", return_value=(
                {"demo": dict(profiles.DEFAULT_PROFILE, excludes=RULES)}, "demo", False)), \
                patch.object(profiles, "load_navigation_mode", create=True, return_value="树形目录"):
            app = SyncApp()
        self.addCleanup(app.destroy)
        app._show_settings()
        app.update()
        panel = app.rule_groups
        self.assertNotIn(0, panel.open_groups)
        from tkinter import ttk
        from types import SimpleNamespace
        headers = [w["text"] for row in panel.body.winfo_children() for w in row.winfo_children()
                   if isinstance(w, ttk.Label) and "（" in w["text"]]
        self.assertIn("默认规则", headers[-1])
        self.assertFalse(any(w["text"] == "移除" for w in panel.controls))
        panel.custom_buttons["data2/"].invoke()
        self.assertFalse(panel.custom_buttons["data2/"].instate(["selected"]))
        panel.custom_buttons["data2/"].invoke()
        self.assertEqual(app.exclude_rules, RULES)
        with patch.object(panel.menu, "tk_popup"):
            panel._context(SimpleNamespace(x_root=20, y_root=20), ".env")
            panel.menu.invoke(0)
        self.assertNotIn(".env", panel.custom_buttons)
        app.update()
        button = panel.custom_buttons["*.log"]
        button.focus_force()
        app.update()
        button.event_generate("<Delete>")
        app.update()
        self.assertNotIn("*.log", panel.custom_buttons)
        app._select_profile("demo")
        panel._toggle(0)
        app.update()
        self.assertEqual(app._settings()["excludes"], RULES)
        self.assertFalse(app.dirty)
        def control(name):
            if name in panel.rule_buttons:
                return panel.rule_buttons[name]
            return next(w for w in panel.controls if w["text"] == name)
        self.assertTrue(control(".git/").instate(["selected"]))
        self.assertFalse(control(".ruff_cache/").instate(["selected"]))
        app.preview_ok = True
        control(".git/").invoke()
        self.assertNotIn(".git/", app.exclude_rules)
        self.assertFalse(app.preview_ok)
        control("恢复默认").invoke()
        self.assertTrue(set(DEFAULTS).issubset(profiles.get_patterns(app.exclude_rules)))
        self.assertIn("data2/", app.exclude_rules)
        self.assertTrue(app.dirty)
        with patch("rsync_gui.rule_groups.AddRule") as dialog:
            dialog.return_value.result = "data1/"
            panel._add(1)
        self.assertEqual(grouped_rules(app.exclude_rules)[1][0], "data1/")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "task.json"
            profiles.export_task(path, "demo", app._settings())
            self.assertEqual(profiles.read_task(path)[1]["excludes"], app.exclude_rules)
        app._set_running(True)
        self.assertTrue(all(w.instate(["disabled"]) for w in panel.controls))
        app._set_running(False)
        with patch("rsync_gui.app.ExcludeDialog") as dialog:
            dialog.return_value.result = RULES + "*.log\n"
            app._edit_excludes()
        self.assertEqual(app.exclude_rules, RULES)
