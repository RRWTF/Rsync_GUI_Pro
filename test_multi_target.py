"""End-to-end multi-target tests with local temporary directories and an SSH stand-in."""

import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from rsync_gui import profiles, reports
from rsync_gui.app import SyncApp


class MultiTargetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.first, self.second = [self.root / name for name in ("src", "one", "two")]
        for directory in (self.src, self.first, self.second):
            directory.mkdir()
        ssh = self.root / "ssh"
        ssh.write_text("""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
while args[0].startswith('-'):
    args = args[2:] if args[0] in ('-p','-i','-J','-o') else args[1:]
if args[0] == 'offline':
    sys.exit(1)
assert args[0] in ('one','two')
os.execvp(args[1], args[1:]) if args[1] == 'rsync' else os.execv('/bin/sh', ['sh','-c',args[1]])
""")
        ssh.chmod(0o755)
        self.task = profiles.task_profile(dict(local_dir=str(self.src), remote_dir=str(self.first),
                                               host="one", use_delete=True))
        self.task["endpoints"].append(dict(self.task["endpoints"][1], id="two", name="第二台",
                                           host="two", directory=str(self.second)))
        for ctx in (patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]),
                    patch.object(reports, "LOG_DIR", self.root / "logs"),
                    patch.object(profiles, "load_profiles", return_value=({"demo": self.task}, "demo", False)),
                    patch.object(profiles, "load_navigation_mode", create=True, return_value="树形目录"),
                    patch("rsync_gui.app.messagebox.askyesno", return_value=True)):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.app = SyncApp()
        self.addCleanup(self.app.destroy)
        self.app.update()
        self.app._select_targets(["remote-a", "two"])

    def wait(self):
        end = time.monotonic() + 12
        while self.app.running and time.monotonic() < end:
            self.app.update()
            time.sleep(.01)
        self.assertFalse(self.app.running)
        self.app.update()

    def test_dropdown_and_persistence(self):
        app = self.app
        self.assertTrue(app.swap_button.instate(["disabled"]))
        self.assertTrue(app.target_entry.instate(["readonly"]))
        app.source_dir.set(str(self.src))
        self.assertEqual(app.endpoints["remote-a"]["directory"], str(self.first))
        path = self.root / "task.json"
        profiles.export_task(path, "demo", app._settings())
        self.assertEqual(profiles.read_task(path)[1]["target_ids"], app.target_ids)
        old = app._settings()
        old.pop("target_ids")
        self.assertEqual(profiles.task_profile(old)["target_ids"], ["remote-a"])
        for keys in ([], ["remote-a", "local"], ["remote-a"] * 2, ["remote-a", "missing"]):
            with self.assertRaises(ValueError):
                profiles.task_profile(dict(old, target_ids=keys))
        app.target_combo.invoke()
        app.update()
        popup = next(w for w in app.winfo_children() if isinstance(w, tk.Toplevel))
        def widgets(parent):
            for child in parent.winfo_children():
                yield child
                yield from widgets(child)
        checks = [w for w in widgets(popup) if isinstance(w, ttk.Checkbutton)]
        self.assertEqual(len(checks), 2)
        checks[0].invoke()
        next(w for w in widgets(popup) if isinstance(w, ttk.Button) and w["text"] == "确定").invoke()
        self.assertEqual(app.target_ids, ["two"])
        self.assertEqual(app.target_dir.get(), str(self.second))
        app._swap_endpoints()
        self.assertEqual(app.source_id, "two")

    def test_separate_file_lists_and_full_sync(self):
        a = self.app
        (self.src / "code.py").write_text("new")
        for d in (self.first, self.second):
            (d / "old.txt").write_text("old")
        a.preview()
        self.wait()
        self.assertTrue(a.preview_ok, a.output.get("1.0", "end"))
        self.assertEqual(a.preview_targets, ["remote-a", "two"])
        self.assertEqual(len({r["path"] for r in a.diff_records if r["relative"] == "code.py"}), 2)
        for i, row in enumerate(a.diff_records):
            if (row["target"], row["relative"]) in (("remote-a", "code.py"), ("two", "old.txt")):
                a._toggle_checked(str(i))
        self.assertEqual(len(a.checked_rows), 2, a.diff_records)
        a.sync_selected()
        self.wait()
        self.assertFalse(a.failed_targets, a.output.get("1.0", "end"))
        self.assertTrue((self.first / "code.py").exists())
        self.assertTrue((self.first / "old.txt").exists())
        self.assertFalse((self.second / "code.py").exists())
        self.assertFalse((self.second / "old.txt").exists())
        a.preview()
        self.wait()
        a.sync()
        self.wait()
        for d in (self.first, self.second):
            self.assertEqual((d / "code.py").read_text(), "new")
            self.assertFalse((d / "old.txt").exists())

    def test_failed_preview_is_excluded_and_stop_halts_queue(self):
        a = self.app
        (self.src / "code.py").write_text("test")
        a.endpoints["remote-a"]["host"] = "offline"
        a.preview()
        self.wait()
        self.assertEqual(a.failed_targets, ["remote-a"])
        self.assertEqual(a.preview_targets, ["two"])
        a.sync()
        self.wait()
        self.assertTrue((self.second / "code.py").exists(), a.output.get("1.0", "end"))
        self.assertFalse((self.first / "code.py").exists())
        self.assertEqual(a.failed_targets, ["remote-a"])
        with patch.object(a.runner, "start") as start:
            a.preview()
            a.cancel()
            a.q.put(("done", "preview", None, 0, False))
            self.wait()
            self.assertEqual(start.call_count, 1)
            self.assertFalse(a.preview_ok)

    def test_sync_failure_continues_and_passwords_are_per_target(self):
        a = self.app
        a.endpoint_passwords.update({"remote-a": "one-password", "two": "two-password"})
        self.assertEqual(a._transfer_passwords("two"), ("two-password", ""))
        a.endpoint_passwords.clear()
        (self.src / "new").write_text("code")
        a.preview()
        self.wait()
        self.assertEqual(a.preview_targets, ["remote-a", "two"])
        with patch.object(a.runner, "start") as start:
            a.sync()
            a.q.put(("error", "offline"))
            a.q.put(("done", "sync", None, 0, False))
            self.wait()
            self.assertEqual([call.args[4]["host"] for call in start.call_args_list], ["one", "two"])
            self.assertEqual(a.failed_targets, ["remote-a"])
        a._select_targets(a.failed_targets)
        self.assertEqual(a.target_ids, ["remote-a"])
        self.assertFalse(a.preview_ok)
