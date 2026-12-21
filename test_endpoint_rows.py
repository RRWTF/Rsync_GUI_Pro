"""Endpoint actions with a temporary demo task and a real Tk window."""

import unittest
from unittest.mock import patch

from rsync_gui import profiles
from rsync_gui.app import SyncApp


class EndpointRowTests(unittest.TestCase):
    def setUp(self):
        with patch.object(profiles, "load_profiles", return_value=(
            {"demo": profiles.DEFAULT_PROFILE.copy()}, "demo", False
        )), patch.object(profiles, "load_navigation_mode", create=True, return_value="树形目录"):
            self.app = SyncApp()
        self.addCleanup(self.app.destroy)
        self.app.update()

    def test_settings_columns_grow_independently(self):
        app = self.app
        app._show_settings()
        heights = []
        for size in ("830x630", "1180x800"):
            app.geometry(size)
            app.update()
            canvas, editor = app.settings_canvas, app.rule_groups
            self.assertLess(canvas.winfo_rootx() + canvas.winfo_width(), editor.winfo_rootx())
            self.assertLessEqual(abs(canvas.winfo_rooty() - editor.winfo_rooty()), 10)
            self.assertGreater(editor.winfo_width(), 230)
            self.assertGreater(editor.winfo_height(), 70)
            heights.append(editor.winfo_height())
        self.assertGreater(heights[1], heights[0] + 100)

    def test_endpoint_row_actions(self):
        app = self.app
        app.geometry('830x630')
        app._show_settings()
        local, remote = app.source_id, app.target_id
        for key in (local, remote):
            self.assertTrue(app.endpoint_buttons[key][2].instate(['disabled']))
        extra = dict(app.endpoints[remote], id="extra", name="备用机", directory="/long" * 60)
        with patch("rsync_gui.app.EndpointDialog") as dialog:
            dialog.return_value.result = (extra, "temporary")
            app._add_endpoint()
            app.update()
            edit, _, delete = app.endpoint_buttons["extra"]
            self.assertLessEqual(delete.winfo_rootx() + delete.winfo_width(),
                                 app.winfo_rootx() + app.winfo_width())
            dialog.return_value.result = (dict(extra, name="新名称"), "temporary")
            edit.invoke()
        self.assertIn("新名称", app.endpoint_labels["extra"]["text"])
        self.assertNotIn("temporary", app.endpoint_labels["extra"]["text"])
        app.target_dir.set("/new")
        self.assertIn("/new", app.endpoint_labels[remote]["text"])
        app._set_running(True)
        for buttons in app.endpoint_buttons.values():
            self.assertTrue(all(b.instate(["disabled"]) for b in buttons))
        app._set_running(False)
        self.assertTrue(app.endpoint_buttons[local][2].instate(["disabled"]))
        with patch("rsync_gui.app.messagebox.askyesno", return_value=True):
            app.endpoint_buttons["extra"][2].invoke()
        self.assertNotIn("extra", app.endpoint_passwords)
        self.assertEqual(set(app.endpoint_buttons), {local, remote})
        self.assertTrue(app.endpoint_buttons[remote][2].instate(["disabled"]))

    def test_duplicate_remote(self):
        app = self.app
        local, remote = app.source_id, app.target_id
        app.endpoints[remote].update(host="orin", directory="/data", jump_host="relay", key_file="/key")
        app.endpoint_passwords[remote] = "temporary"
        original = app.endpoints[remote].copy()
        self.assertTrue(app.endpoint_buttons[local][1].instate(["disabled"]))
        with patch("rsync_gui.app.EndpointDialog") as dialog:
            dialog.return_value.result = None
            app.endpoint_buttons[remote][1].invoke()
            self.assertEqual(len(app.endpoints), 2)
            def accept(parent, endpoint, names, password=""):
                self.assertEqual(password, "")
                endpoint["directory"] = "/other"
                dialog.return_value.result = (endpoint, "")
                return dialog.return_value
            dialog.side_effect = accept
            for suffix in ("-副本", "-副本2"):
                app.endpoint_buttons[remote][1].invoke()
                key = next(reversed(app.endpoints))
                self.assertNotIn(key, (local, remote))
                self.assertEqual(app.endpoints[key], dict(original, id=key,
                                 name=original["name"] + suffix, directory="/other"))
        self.assertEqual(len(app.endpoints), 4)
        self.assertEqual(app.endpoints[remote], original)
        self.assertEqual((app.source_id, app.target_id), (local, remote))
