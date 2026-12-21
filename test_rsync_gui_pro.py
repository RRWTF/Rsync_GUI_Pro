#!/usr/bin/env python3
"""Regression tests; run: xvfb-run -a python3 -m unittest -v test_rsync_gui_pro.py"""

import csv
import json
import os
import queue
import shlex
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from unittest.mock import patch

import rsync_gui_pro as g
from rsync_gui import app as gui
from rsync_gui import commands, reports, ssh
from rsync_gui import profiles as profile_store
from rsync_gui.runner import SyncRunner


class CoreTests(unittest.TestCase):
    def test_bridge_command_keeps_both_passwords_out_of_arguments(self):
        p = {**self.profile, "direction": "remote", "dest_host": "target",
             "dest_dir": "/srv/data", "remote_reverse": True}
        with patch.object(commands.shutil, "which", return_value="/bin/tool"):
            command, env = g.build_rsync(p, "password-a", True, "password-b")
        self.assertIn("bridge.py", command[1])
        self.assertEqual(env["SSHPASS"], "password-a")
        self.assertEqual(env["RSYNC_GUI_DEST_PASSWORD"], "password-b")
        self.assertNotIn("password-a", shlex.join(command))
        self.assertNotIn("password-b", shlex.join(command))
        source, target = profile_store.remote_endpoints(g.sanitized_profile(p))
        self.assertEqual((source["host"], source["remote_dir"]), ("target", "/srv/data"))
        self.assertEqual(target["host"], self.profile["host"])

    def test_remote_to_remote_preview_selective_delete_and_full_transfer(self):
        fakebin = Path(self.temp.name, "bin")
        fakebin.mkdir()
        fake_ssh = fakebin / "ssh"
        fake_ssh.write_text("""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
while args and args[0].startswith('-'):
    args = args[2:] if args[0] in ('-p', '-o', '-i', '-J') else args[1:]
os.execv('/bin/sh', ['/bin/sh', '-c', ' '.join(args[1:])])
""")
        fake_ssh.chmod(0o755)
        destination = Path(self.temp.name, "destination")
        destination.mkdir()
        (self.src / "chosen.txt").write_text("ABCD")
        (destination / "chosen.txt").write_text("WXYZ")
        metadata = (self.src / "chosen.txt").stat()
        os.utime(destination / "chosen.txt", ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
        (self.src / "unselected.txt").write_text("keep out")
        (self.src / "excluded.log").write_text("excluded")
        (destination / "delete.txt").write_text("remove")
        (destination / "keep.txt").write_text("keep")
        p = {
            **self.profile,
            "direction": "remote",
            "remote_route": "direct",
            "host": "source",
            "local_dir": "",
            "remote_dir": str(self.src),
            "dest_host": "target",
            "dest_dir": str(destination),
            "use_delete": True,
            "compare_mode": "checksum",
            "excludes": "*.log",
        }
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            command, env = g.build_rsync(p, "", True)
            output = subprocess.run(command, env=env, check=True, capture_output=True, text=True).stdout
            records = [r for line in output.splitlines() if (r := g.parse_diff(line))]
            self.assertIn("chosen.txt", [r["path"] for r in records])
            self.assertNotIn("excluded.log", [r["path"] for r in records])
            self.assertEqual((destination / "chosen.txt").read_text(), "WXYZ")
            selected = [r for r in records if r["path"] in ("chosen.txt", "delete.txt")]
            jobs, paths = g.make_selection_jobs(p, "", selected)
            events = queue.Queue()
            SyncRunner(events)._run(None, None, "selective", None, p, "", jobs, paths)
            messages = []
            while not events.empty():
                messages.append(events.get_nowait())
            self.assertEqual(messages[-1], ("done", "selective", None, 0, False), messages)
            self.assertTrue(all(not path.exists() for path in paths))
            self.assertEqual((destination / "chosen.txt").read_text(), "ABCD")
            self.assertFalse((destination / "unselected.txt").exists())
            self.assertFalse((destination / "delete.txt").exists())
            self.assertTrue((destination / "keep.txt").exists())
            command, env = g.build_rsync(p, "", False)
            subprocess.run(command, env=env, check=True, capture_output=True)
            self.assertTrue((destination / "unselected.txt").exists())
            self.assertFalse((destination / "keep.txt").exists())
            reverse = {**p, "remote_dir": str(destination), "dest_dir": str(self.src)}
            command, env = g.build_rsync(reverse, "", False)
            subprocess.run(command, env=env, check=True, capture_output=True)

    def test_remote_destination_validation_and_source_password(self):
        p = {
            **self.profile,
            "direction": "remote",
            "remote_route": "direct",
            "local_dir": "",
            "dest_host": "target_alias",
            "dest_dir": "/srv/data",
            "dest_port": "2224",
            "dest_user": "deploy",
        }
        with patch.object(commands.shutil, "which", return_value="/bin/tool"):
            command, env = g.build_rsync(p, "secret", True)
        self.assertEqual(env["SSHPASS"], "secret")
        self.assertNotIn("secret", shlex.join(command))
        inner = shlex.split(command[-1])
        target_ssh = shlex.split(inner[inner.index("-e") + 1])
        self.assertEqual(target_ssh[target_ssh.index("-p") + 1], "2224")
        self.assertIn("BatchMode=yes", target_ssh)
        self.assertNotIn("sshpass", target_ssh)
        self.assertEqual(inner[-1], "deploy@target_alias:/srv/data/")
        for field, value in (
            ("dest_host", "-option"),
            ("dest_dir", "/"),
            ("dest_dir", "/a/../b"),
            ("dest_port", "65536"),
            ("dest_user", "a;cmd"),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                g.validate_profile({**p, field: value})

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.src = Path(self.temp.name, "src")
        self.src.mkdir()
        self.profile = g.DEFAULT_PROFILE.copy()
        self.profile.update(
            host="server.example.com", user="robot", port="2222", local_dir=str(self.src), remote_dir="/tmp/project"
        )

    def test_command_ssh_and_filters(self):
        p = {**self.profile, "excludes": ".git/\n# a comment\n*.log", "use_delete": True}
        with patch.object(commands.shutil, "which", side_effect=lambda x: "/usr/bin/" + x):
            cmd, env = g.build_rsync(p, "", True)
        self.assertIn("--dry-run", cmd)
        self.assertIn("--delete", cmd)
        self.assertIn("--exclude=.git/", cmd)
        self.assertIn("--exclude=*.log", cmd)
        self.assertNotIn("--exclude=# a comment", cmd)
        self.assertEqual(cmd[-1], "robot@server.example.com:/tmp/project/")
        self.assertIn("BatchMode=yes", cmd[cmd.index("-e") + 1])
        self.assertNotIn("SSHPASS", env)

    def test_jump_route_shared_by_transfers_and_mkdir(self):
        p = {**self.profile, "jump_host": "gateway, ops@bastion.example.com:2201"}
        full, _ = g.build_rsync(p, "", True)
        selective, _ = g.build_selective_rsync(p, "", self.src / "list")
        mkdir = g.build_remote_mkdir(p, "")
        transport = shlex.split(full[full.index("-e") + 1])
        self.assertEqual(transport[transport.index("-J") + 1], "gateway,ops@bastion.example.com:2201")
        self.assertEqual(shlex.split(selective[selective.index("-e") + 1]), transport)
        self.assertEqual(mkdir, transport + ["robot@server.example.com", "mkdir -p -- /tmp/project"])
        for bad in ("-oProxyCommand=foo", "foo;bar", "foo,,bar", "foo:0", "foo:65536"):
            with self.subTest(jump_host=bad), self.assertRaises(ValueError):
                g.validate_profile({**p, "jump_host": bad})

    def test_alias_uses_openssh_user_port_key_and_jump(self):
        config = self.src / "config"
        config.write_text(
            "Host lab_target\n  HostName target.example.com\n"
            "  User deploy\n  Port 2203\n  IdentityFile ~/.ssh/lab_ed25519\n"
            "  ProxyJump bastion\n  RemoteCommand tmux\n  RequestTTY force\n"
        )
        p = {**self.profile, "host": "lab_target", "user": "", "port": "", "key_file": " "}
        cmd, _ = g.build_rsync(p, "", True)
        self.assertEqual(cmd[-1], "lab_target:/tmp/project/")
        mkdir = g.build_remote_mkdir(p, "")
        self.assertEqual(mkdir[-2], "lab_target")
        resolved = subprocess.run(
            mkdir[:-2] + ["-G", "-F", str(config), mkdir[-2]], capture_output=True, text=True, check=True
        ).stdout.splitlines()
        for option in (
            "user deploy",
            "hostname target.example.com",
            "port 2203",
            "identityfile ~/.ssh/lab_ed25519",
            "proxyjump bastion",
            "requesttty false",
        ):
            self.assertIn(option, resolved)
        self.assertNotIn("remotecommand tmux", resolved)

    def test_ssh_alias_discovery_follows_includes_and_skips_patterns(self):
        includes = self.src / "config.d"
        includes.mkdir()
        config = self.src / "config"
        config.write_text('HOST = "target_one" target-two * !other # ignored\n' 'Include "config.d/*.conf" missing\n')
        (includes / "jump.conf").write_text("Host jump target_one dev-*\nInclude nested config\n")
        (self.src / "nested").write_text("hOsT nested? final\n")
        self.assertEqual(ssh.read_ssh_aliases(config), ["final", "jump", "target-two", "target_one"])
        self.assertEqual(ssh.read_ssh_aliases(self.src / "missing"), [])

    def test_import_device_directory(self):
        from types import SimpleNamespace
        app = SimpleNamespace(profiles={"已有": {**self.profile, "local_dir": "/home/demo"}})
        confirm = gui.SyncApp._confirm_import_directory
        task = profile_store.task_profile({**self.profile, "local_dir": "/Users/demo",
                                           "host": "orin", "excludes": "custom/"})
        with patch.object(gui.messagebox, "askyesnocancel", return_value=True) as ask, \
                patch.object(gui.filedialog, "askdirectory", return_value="/home/new") as choose:
            self.assertTrue(confirm(app, "已有", task))
            self.assertEqual(profile_store.transfer_profile(task)["local_dir"], "/home/demo")
            ask.return_value = False
            self.assertTrue(confirm(app, "新任务", task))
            result = profile_store.transfer_profile(task)
            self.assertEqual((result["local_dir"], result["host"], result["excludes"]),
                             ("/home/new", "orin", "custom/"))
            choose.return_value = ""
            self.assertFalse(confirm(app, "取消", task))
            ask.reset_mock()
            remote = profile_store.task_profile({**self.profile, "direction": "remote"})
            self.assertTrue(confirm(app, "远程", remote))
            ask.assert_not_called()
            self.assertEqual(next(e["directory"] for e in remote["endpoints"] if e["kind"] == "local"), "")

    def test_task_file_roundtrip(self):
        task = profile_store.task_profile({**self.profile, "excludes": "mine/", "omit_dir_times": False})
        self.assertIn(".ruff_cache/", profile_store.DEFAULT_EXCLUDES.splitlines())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.json"
            task["endpoints"][1]["password"] = "never-export"
            profile_store.export_task(path, "示例", task)
            self.assertNotIn("never-export", path.read_text())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(profile_store.read_task(path), ("示例", profile_store.task_profile(task)))
            data = json.loads(path.read_text())
            data["task"]["target_id"] = "missing"
            for invalid in (data, {}, [], {"format": "rsync-gui-task-v1", "name": "示例"}):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError):
                    profile_store.read_task(path)

    def test_omit_dir_times(self):
        legacy = self.profile.copy()
        legacy.pop("omit_dir_times", None)
        task = profile_store.task_profile(legacy)
        self.assertTrue(task["omit_dir_times"])
        with tempfile.NamedTemporaryFile() as f:
            for enabled in (True, False):
                task["omit_dir_times"] = enabled
                p = profile_store.transfer_profile(task)
                for preview in (True, False):
                    cmd, _ = g.build_rsync(p, "", preview)
                    self.assertEqual("--omit-dir-times" in cmd, enabled)
                cmd, _ = g.build_selective_rsync(p, "", Path(f.name), delete_missing=False)
                self.assertEqual("--omit-dir-times" in cmd, enabled)

    def test_compare_modes_in_full_and_selective_commands(self):
        with patch.object(commands.shutil, "which", side_effect=lambda x: "/usr/bin/" + x):
            for mode in ("quick", "checksum"):
                p = {**self.profile, "compare_mode": mode}
                for direction in ("upload", "download"):
                    p["direction"] = direction
                    for dry_run in (True, False):
                        cmd, _ = g.build_rsync(p, "", dry_run)
                        self.assertEqual("--checksum" in cmd, mode == "checksum")
                        self.assertEqual("--dry-run" in cmd, dry_run)
                    with tempfile.NamedTemporaryFile() as f:
                        for delete_missing in (False, True):
                            cmd, _ = g.build_selective_rsync(p, "", Path(f.name), delete_missing=delete_missing)
                            self.assertEqual("--checksum" in cmd, mode == "checksum")
                            self.assertEqual("--delete-missing-args" in cmd, delete_missing)
                            self.assertNotIn("--delete", cmd)

    def test_checksum_selective_transfer_detects_content_change_using_stub(self):
        fakebin = Path(self.temp.name, "bin")
        fakebin.mkdir()
        fake_ssh = fakebin / "ssh"
        fake_ssh.write_text("""#!/usr/bin/env python3
import os, sys
args=sys.argv[1:]
while args and args[0].startswith('-'):
    if args[0] in ('-p', '-o', '-i', '-l', '-F'): args=args[2:]
    else: args=args[1:]
os.execv('/bin/sh', ['/bin/sh', '-c', ' '.join(args[1:])])
""")
        fake_ssh.chmod(0o755)
        dst = Path(self.temp.name, "dst")
        dst.mkdir()
        (self.src / "selected.py").write_text("old1", encoding="utf-8")
        (dst / "selected.py").write_text("new2", encoding="utf-8")
        (self.src / "unselected.py").write_text("nope", encoding="utf-8")
        st = (self.src / "selected.py").stat()
        os.utime(dst / "selected.py", ns=(st.st_atime_ns, st.st_mtime_ns))
        p = {**self.profile, "host": "localhost", "remote_dir": str(dst), "compare_mode": "checksum"}
        rows = [{"status": "更新", "path": "selected.py"}]
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            jobs, temp_paths = g.make_selection_jobs(p, "", rows)
            self.addCleanup(lambda: [f.unlink(missing_ok=True) for f in temp_paths])
            self.assertIn("--checksum", jobs[0][0])
            subprocess.run(jobs[0][0], env=jobs[0][1], capture_output=True, check=True)
        self.assertEqual((dst / "selected.py").read_text(), "old1")
        self.assertFalse((dst / "unselected.py").exists())

    def test_checksum_detects_equal_size_equal_mtime_content_change(self):
        src = self.src
        dest = Path(self.temp.name, "local-dest")
        dest.mkdir()
        (src / "same.txt").write_text("ABCD", encoding="utf-8")
        (dest / "same.txt").write_text("WXYZ", encoding="utf-8")
        st = (src / "same.txt").stat()
        os.utime(dest / "same.txt", ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual((src / "same.txt").stat().st_mtime_ns, (dest / "same.txt").stat().st_mtime_ns)
        base = ["rsync", "-ani", f"--out-format={g.MARKER}|%i|%l|%n"]
        fast = subprocess.run(base + [str(src) + "/", str(dest) + "/"], capture_output=True, text=True, check=True)
        strong = subprocess.run(
            base + ["--checksum", str(src) + "/", str(dest) + "/"], capture_output=True, text=True, check=True
        )
        self.assertFalse(
            any((r := g.parse_diff(line)) and r["path"] == "same.txt" for line in fast.stdout.splitlines())
        )
        self.assertTrue(
            any((r := g.parse_diff(line)) and r["path"] == "same.txt" for line in strong.stdout.splitlines())
        )
        subprocess.run(["rsync", "-ac", str(src) + "/", str(dest) + "/"], check=True)
        self.assertEqual((dest / "same.txt").read_text(), "ABCD")

    def test_password_not_in_args(self):
        with patch.object(commands.shutil, "which", side_effect=lambda x: "/usr/bin/" + x):
            cmd, env = g.build_rsync(self.profile, "super-secret", True)
        self.assertEqual(env["SSHPASS"], "super-secret")
        self.assertNotIn("super-secret", " ".join(cmd))
        self.assertIn("sshpass -e", " ".join(cmd))

    def test_download_direction(self):
        p = {**self.profile, "direction": "download"}
        with patch.object(commands.shutil, "which", side_effect=lambda x: "/usr/bin/" + x):
            cmd, _ = g.build_rsync(p, "", True)
        self.assertTrue(cmd[-2].startswith("robot@"))
        self.assertEqual(cmd[-1], str(self.src) + "/")

    def test_safety_validation(self):
        for remote in ("/", "/foo/../", "/a;rm -rf /tmp", "relative", "/a b"):
            with self.subTest(remote=remote):
                with self.assertRaises(ValueError):
                    g.validate_profile({**self.profile, "remote_dir": remote})
        with self.assertRaises(ValueError):
            g.validate_profile({**self.profile, "host": "-unsafe"})
        with self.assertRaises(ValueError):
            g.validate_profile({**self.profile, "local_dir": "/"})

    def test_full_upload_download_using_local_rsync_ssh_transport_stub(self):
        """Exercise rsync remote-shell protocol locally; not a real SSH security test."""
        fakebin = Path(self.temp.name, "bin")
        fakebin.mkdir()
        fake_ssh = fakebin / "ssh"
        fake_ssh.write_text("""#!/usr/bin/env python3
import os, sys
args=sys.argv[1:]
while args and args[0].startswith('-'):
    if args[0] in ('-p', '-o', '-i', '-l', '-F'):
        args=args[2:]
    else:
        args=args[1:]
assert len(args) > 1, args
os.execv('/bin/sh', ['/bin/sh', '-c', ' '.join(args[1:])])
""")
        fake_ssh.chmod(0o755)
        envpath = str(fakebin) + os.pathsep + os.environ["PATH"]
        remote = Path(self.temp.name, "remote", "project")
        (self.src / "main.py").write_text("print(42)", encoding="utf-8")
        (self.src / ".git").mkdir()
        (self.src / ".git" / "HEAD").write_text("ignored", encoding="utf-8")
        profile = {**self.profile, "host": "localhost", "remote_dir": str(remote)}
        with patch.dict(os.environ, {"PATH": envpath}):
            dry, env = g.build_rsync(profile, "", True)
            out = subprocess.run(dry, env=env, capture_output=True, text=True, check=True)
            self.assertTrue(
                any((rec := g.parse_diff(line)) and rec["path"] == "main.py" for line in out.stdout.splitlines())
            )
            self.assertFalse(remote.exists(), "dry-run should not create remote directory")
            mk = g.build_remote_mkdir(profile, "")
            subprocess.run(mk, env=env, check=True, capture_output=True)
            sync, env = g.build_rsync(profile, "", False)
            subprocess.run(sync, env=env, check=True, capture_output=True)
            self.assertEqual((remote / "main.py").read_text(encoding="utf-8"), "print(42)")
            self.assertFalse((remote / ".git").exists())
            download = Path(self.temp.name, "download")
            profile["direction"] = "download"
            profile["local_dir"] = str(download)
            dry, env = g.build_rsync(profile, "", True)
            subprocess.run(dry, env=env, check=True, capture_output=True)
            download.mkdir()
            sync, env = g.build_rsync(profile, "", False)
            subprocess.run(sync, env=env, check=True, capture_output=True)
            self.assertEqual((download / "main.py").read_text(encoding="utf-8"), "print(42)")

    def test_parser(self):
        samples = [
            (">f+++++++++|12|new.py", "新增"),
            (">f..t......|12|modified.py", "更新"),
            ("*deleting  |0|obsolete.py", "删除"),
            ("cd+++++++++|4096|build/", "目录"),
            (".f...p.....|1|attrs.py", "属性"),
        ]
        for body, expected in samples:
            self.assertEqual(g.parse_diff(g.MARKER + "|" + body)["status"], expected)
        self.assertIsNone(g.parse_diff("not relevant"))
        self.assertEqual(g.parse_diff(g.MARKER + "|>f+++++++++|3|a|b")["path"], "a|b")

    def test_rsync_real_preview_with_delete_and_exclusions(self):
        dst = Path(self.temp.name, "dest")
        dst.mkdir()
        (self.src / "modified.txt").write_text("new content", encoding="utf-8")
        (self.src / "added.txt").write_text("hello", encoding="utf-8")
        (self.src / ".git").mkdir()
        (self.src / ".git" / "config").write_text("private", encoding="utf-8")
        (dst / "modified.txt").write_text("old", encoding="utf-8")
        (dst / "removed.txt").write_text("remove", encoding="utf-8")
        (dst / ".git").mkdir()
        (dst / ".git" / "cache").write_text("keep excluded", encoding="utf-8")
        cmd = [
            "rsync",
            "-ani",
            "--delete",
            "--exclude=.git/",
            f"--out-format={g.MARKER}|%i|%l|%n%L",
            f"{self.src}/",
            f"{dst}/",
        ]
        output = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        records = [g.parse_diff(line) for line in output.splitlines()]
        records = [r for r in records if r]
        got = {r["path"]: r["status"] for r in records}
        self.assertEqual(got["added.txt"], "新增")
        self.assertEqual(got["modified.txt"], "更新")
        self.assertEqual(got["removed.txt"], "删除")
        self.assertFalse(any(".git" in r["path"] for r in records))
        self.assertTrue((dst / "removed.txt").exists(), "dry-run should not change target")

    def test_selective_upload_download_and_exact_delete_over_ssh_stub(self):
        fakebin = Path(self.temp.name, "bin")
        fakebin.mkdir()
        fake_ssh = fakebin / "ssh"
        fake_ssh.write_text("""#!/usr/bin/env python3
import os, sys
args=sys.argv[1:]
while args and args[0].startswith('-'):
    if args[0] in ('-p','-o','-i','-l','-F'):
        args=args[2:]
    else:
        args=args[1:]
assert len(args)>1, args
os.execv('/bin/sh',['/bin/sh','-c',' '.join(args[1:])])
""")
        fake_ssh.chmod(0o755)
        remote = Path(self.temp.name, "server", "project")
        remote.mkdir(parents=True)
        (self.src / "sub").mkdir()
        (self.src / "sub" / "chosen.py").write_text("chosen")
        (self.src / "ignored.py").write_text("unselected")
        (remote / "old.txt").write_text("delete me")
        (remote / "other.txt").write_text("do not delete")
        (remote / "ignored.py").write_text("keep unchanged")
        p = {**self.profile, "host": "localhost", "remote_dir": str(remote), "use_delete": True}
        rows = [{"status": "新增", "path": "sub/chosen.py"}, {"status": "删除", "path": "old.txt"}]
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            jobs, paths = g.make_selection_jobs(p, "", rows)
        self.addCleanup(lambda: [f.unlink(missing_ok=True) for f in paths])
        self.assertEqual(len(jobs), 2)
        self.assertTrue(all("--delete" not in job[0] for job in jobs))
        self.assertIn("--delete-missing-args", jobs[1][0])
        self.assertIn("--no-recursive", jobs[0][0])
        self.assertIn(b"sub/chosen.py\x00", paths[0].read_bytes())
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            for cmd, env, stage in jobs:
                subprocess.run(cmd, env=env, check=True, capture_output=True)
        self.assertEqual((remote / "sub" / "chosen.py").read_text(), "chosen")
        self.assertEqual((remote / "ignored.py").read_text(), "keep unchanged")
        self.assertEqual((remote / "other.txt").read_text(), "do not delete")
        self.assertFalse((remote / "old.txt").exists())
        download = Path(self.temp.name, "download")
        download.mkdir()
        (download / "keep.txt").write_text("safe")
        dp = {**p, "direction": "download", "local_dir": str(download)}
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            jobs, paths2 = g.make_selection_jobs(dp, "", [{"status": "新增", "path": "sub/chosen.py"}])
        self.addCleanup(lambda: [f.unlink(missing_ok=True) for f in paths2])
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            subprocess.run(jobs[0][0], env=jobs[0][1], check=True, capture_output=True)
        self.assertEqual((download / "sub" / "chosen.py").read_text(), "chosen")
        self.assertEqual((download / "keep.txt").read_text(), "safe")

    def test_selective_path_validation_and_symlink_preview(self):
        for item in ("../escape", "/absolute", "dir/../escape", "dir//bad", "bad\nline", "bad\x00x"):
            self.assertIsNone(g.selected_file_path({"status": "新增", "path": item}))
        self.assertIsNone(g.selected_file_path({"status": "目录", "path": "dir/"}))
        self.assertIsNone(g.selected_file_path({"status": "删除", "path": "old-dir/"}))
        self.assertEqual(g.selected_file_path({"status": "新增", "path": "src/main.py"}), "src/main.py")
        self.assertEqual(g.parse_diff(g.MARKER + "|cL+++++++++|9|link")["path"], "link")
        self.assertEqual(g.parse_diff(g.MARKER + "|>f+++++++++|2|a\\#012b")["path"], "a\nb")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config_dir = Path(self.tmp.name, "config")
        self.patcher = patch.multiple(
            profile_store,
            APP_DIR=config_dir,
            PROFILES_FILE=config_dir / "profiles.json",
            OLD_CONFIG_FILE=config_dir / "config.json",
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_default_profile_has_empty_user_and_directories(self):
        profiles, active, migrated = g.load_profiles()
        self.assertFalse(migrated)
        for field in ("user", "local_dir", "remote_dir"):
            self.assertEqual(profiles[active][field], "")
        with self.assertRaises(ValueError):
            g.validate_profile(profiles[active])

    def test_persist_roundtrip_permissions_and_no_password(self):
        profiles = {"Server-A": {**g.DEFAULT_PROFILE, "host": "192.168.1.20", "jump_host": "gateway"}}
        g.persist_profiles(profiles, "Server-A")
        actual, active, migrated = g.load_profiles()
        self.assertEqual(actual, profiles)
        self.assertEqual(active, "Server-A")
        self.assertFalse(migrated)
        self.assertEqual(stat.S_IMODE(profile_store.PROFILES_FILE.stat().st_mode), 0o600)
        self.assertNotIn("password", profile_store.PROFILES_FILE.read_text(encoding="utf-8"))

    def test_old_task_missing_compare_mode_defaults_to_quick(self):
        profile_store.APP_DIR.mkdir(parents=True)
        legacy = {k: v for k, v in g.DEFAULT_PROFILE.items() if k not in ("compare_mode", "jump_host")}
        profile_store.PROFILES_FILE.write_text(
            json.dumps({"schema": 2, "active": "existing", "profiles": {"existing": legacy}})
        )
        profiles, active, _ = g.load_profiles()
        self.assertEqual(profiles[active]["compare_mode"], "quick")
        self.assertEqual(profiles[active]["jump_host"], "")
        self.assertEqual(g.sanitized_profile({"compare_mode": "unknown"})["compare_mode"], "quick")

    def test_migrate_old_single_profile(self):
        profile_store.APP_DIR.mkdir(parents=True)
        profile_store.OLD_CONFIG_FILE.write_text(
            json.dumps({"host": "host.example", "user": "root", "excludes": "*.pyc", "password": "secret"})
        )
        profiles, active, migrated = g.load_profiles()
        self.assertTrue(migrated)
        self.assertEqual(profiles[active]["excludes"], "*.pyc")
        self.assertNotIn("password", profiles[active])


class RunnerTests(unittest.TestCase):
    def test_cancel_cleans_file_list_before_completion_and_runner_can_restart(self):
        events = queue.Queue()
        runner = SyncRunner(events)
        self.addCleanup(runner.cancel)
        with tempfile.TemporaryDirectory() as directory:
            filelist = Path(directory, "selected.lst")
            filelist.touch()
            runner.start(
                [sys.executable, "-u", "-c", 'import time; print("ready"); time.sleep(10)'],
                None,
                "preview",
                "first",
                temp_paths=[filelist],
            )
            self.assertEqual(events.get(timeout=5), ("log", "ready"))
            runner.cancel()
            kind, mode, signature, code, cancelled = events.get(timeout=5)
            self.assertEqual((kind, mode, signature, cancelled), ("done", "preview", "first", True))
            self.assertNotEqual(code, 0)
            self.assertFalse(filelist.exists())

        runner.start([sys.executable, "-c", "pass"], None, "preview", "second")
        self.assertEqual(events.get(timeout=5), ("done", "preview", "second", 0, False))


class ReportTests(unittest.TestCase):
    def test_history_log_permissions_and_csv_filename_escaping(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(reports, "LOG_DIR", Path(directory, "logs")):
                log, log_path = reports.open_history_log("server/tasks")
            with log:
                log.write("preview\n")
            self.assertEqual(log_path.parent, Path(directory, "logs"))
            self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)
            self.assertEqual(log_path.read_text(encoding="utf-8"), "preview\n")

            csv_path = Path(directory, "preview.csv")
            row = {"status": "新增", "bytes": 10, "path": "=file", "code": ">f+++++++++"}
            reports.write_diff_csv(str(csv_path), [row], {0})
            with csv_path.open(encoding="utf-8-sig", newline="") as stream:
                header, data = list(csv.reader(stream))
            self.assertEqual(header[0], "已勾选")
            self.assertEqual(data, ["是", "新增", "10", "'=file", ">f+++++++++"])


class GuiTests(unittest.TestCase):
    def test_remote_mode_routes_confirmation_and_persists_destination(self):
        self.app._show_settings()
        for field, value in {
            "direction": "remote",
            "host": "source",
            "remote_dir": "/srv/source",
            "dest_host": "target",
            "dest_user": "deploy",
            "dest_port": "2224",
            "dest_dir": "/srv/target",
        }.items():
            self.app.vars[field].set(value)
        self.app.update()
        self.assertTrue(self.app.destination_frame.winfo_ismapped())
        self.assertTrue(all(widget.winfo_manager() == "" for widget in self.app.local_path_widgets))
        self.assertIn("source:22:/srv/source", self.app.route_summary.get())
        self.assertEqual(
            self.app._target_description(self.app._settings()),
            "deploy@target:2224:/srv/target",
        )
        self.assertTrue(self.app._save_profile())
        saved, active, _ = g.load_profiles()
        self.assertEqual(saved[active]["direction"], "remote")
        self.assertEqual(saved[active]["dest_dir"], "/srv/target")
        self.app.vars["remote_reverse"].set(True)
        self.assertEqual(self.app._target_description(self.app._settings()), "source:22:/srv/source")
        self.assertIn("deploy@target:2224:/srv/target", self.app.route_summary.get())
        self.assertTrue(self.app._save_profile())
        self.assertTrue(g.load_profiles()[0][active]["remote_reverse"])
        self.app.preview_ok = True
        self.app.vars["dest_host"].set("another-target")
        self.assertFalse(self.app.preview_ok)
        self.app.vars["direction"].set("upload")
        self.app.update()
        self.assertFalse(self.app.destination_frame.winfo_ismapped())
        self.assertTrue(all(widget.winfo_manager() == "grid" for widget in self.app.local_path_widgets))

    def test_both_remote_aliases_use_local_candidates_and_clear_their_own_overrides(self):
        with patch.object(gui, "read_ssh_aliases", return_value=["host-a", "host-b"]):
            self.app._refresh_ssh_aliases()
        self.assertEqual(self.app.host_combo["values"], self.app.dest_host_combo["values"])
        self.app.vars["host"].set("host-a")
        self.app.password.set("a-password")
        for field in ("dest_user", "dest_port", "dest_key_file", "dest_jump_host"):
            self.app.vars[field].set("old-value")
        self.app.dest_password.set("old-password")
        self.app.dest_host_combo.current(1)
        self.app._choose_dest_alias()
        self.assertEqual(self.app.vars["dest_host"].get(), "host-b")
        self.assertEqual(self.app.vars["host"].get(), "host-a")
        self.assertEqual(self.app.password.get(), "a-password")
        self.assertEqual(self.app.dest_password.get(), "")
        self.assertTrue(all(self.app.vars[field].get() == ""
                            for field in ("dest_user", "dest_port", "dest_key_file", "dest_jump_host")))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config_dir = Path(self.tmp.name, "config")
        self.patcher = patch.multiple(
            profile_store,
            APP_DIR=config_dir,
            PROFILES_FILE=config_dir / "profiles.json",
            OLD_CONFIG_FILE=config_dir / "config.json",
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        log_patcher = patch.object(reports, "LOG_DIR", Path(self.tmp.name, "logs"))
        log_patcher.start()
        self.addCleanup(log_patcher.stop)
        self.app = g.SyncApp()
        self.app.update()
        self.addCleanup(self.app.destroy)

    def test_profile_create_duplicate_rename_switch(self):
        self.app.vars["host"].set("first.example.com")
        self.assertTrue(self.app._save_profile())
        with patch.object(simpledialog, "askstring", return_value="第二台服务器"):
            self.app._copy_profile()
        self.assertEqual(self.app.active_name, "第二台服务器")
        self.assertEqual(self.app.vars["host"].get(), "first.example.com")
        with patch.object(simpledialog, "askstring", return_value="训练机上传"):
            self.app._rename_profile()
        self.assertEqual(self.app.active_name, "训练机上传")
        self.app.vars["host"].set("other.example.com")
        self.assertTrue(self.app._save_profile())
        self.app.profile_var.set("默认任务")
        self.app._switch_profile()
        self.assertEqual(self.app.vars["host"].get(), "first.example.com")
        self.app.profile_var.set("训练机上传")
        self.app._switch_profile()
        self.assertEqual(self.app.vars["host"].get(), "other.example.com")

    def test_visual_diff_render_filter_and_sort(self):
        self.app.diff_records = [
            {"status": "新增", "path": "a.py", "bytes": 2000, "code": ">f+++++++++"},
            {"status": "删除", "path": "old.py", "bytes": 0, "code": "*deleting"},
            {"status": "更新", "path": "b.py", "bytes": 1300, "code": ">f..t......"},
        ]
        self.app._render_rows()
        self.assertEqual(len(self.app.tree.get_children()), 3)
        self.app.filter_var.set("新增")
        self.app._render_rows()
        self.assertEqual(len(self.app.tree.get_children()), 1)
        self.app.filter_var.set("全部")
        self.app._render_rows()
        self.app._sort_by("size")
        first_id = self.app.tree.get_children()[0]
        self.assertEqual(self.app.tree.set(first_id, "path"), "old.py")

    def test_compact_main_and_settings_tab(self):
        self.assertEqual(self.app.tabs.select(), str(self.app.diff_tab))
        self.app._show_settings()
        self.assertEqual(self.app.tabs.select(), str(self.app.settings_tab))
        self.app.vars["host"].set("192.168.1.100")
        self.app.vars["user"].set("demo")
        self.app.vars["remote_dir"].set("/srv/project")
        self.assertIn("demo@192.168.1.100:22", self.app.route_summary.get())
        self.assertIn("/srv/project", self.app.route_summary.get())
        self.app._save_and_return()
        self.assertEqual(self.app.tabs.select(), str(self.app.diff_tab))
        self.assertEqual(g.load_profiles()[0][self.app.active_name]["host"], "192.168.1.100")

    def test_selecting_ssh_alias_clears_manual_overrides_and_saves_alias(self):
        self.app._show_settings()
        self.app.update()
        ssh_dir = Path(self.tmp.name, ".ssh")
        ssh_dir.mkdir()
        (ssh_dir / "config").write_text("Host lab_target\n")
        overrides = {"user": "old", "port": "1234", "key_file": "/old/key", "jump_host": "old-gateway"}
        for field, value in overrides.items():
            self.app.vars[field].set(value)
        self.app.password.set("old-password")
        self.app.preview_ok = True
        with patch.object(Path, "home", return_value=ssh_dir.parent):
            self.app._refresh_ssh_aliases()
        self.app.host_combo.current(0)
        self.app.host_combo.event_generate("<<ComboboxSelected>>")
        self.assertEqual(self.app.vars["host"].get(), "lab_target")
        self.assertTrue(all(self.app.vars[field].get() == "" for field in overrides))
        self.assertEqual(self.app.password.get(), "")
        self.assertFalse(self.app.preview_ok)
        self.assertIn("lab_target", self.app.route_summary.get())
        self.assertTrue(self.app._save_profile())
        profiles, active, _ = g.load_profiles()
        self.assertEqual(profiles[active]["host"], "lab_target")
        self.assertEqual(profiles[active]["port"], "")

    def test_compare_mode_is_next_to_delete_and_saved_in_profile(self):
        self.assertEqual(self.app.vars["compare_mode"].get(), "quick")
        self.assertEqual(self.app.compare_choice.get(), g.COMPARE_LABELS["quick"])
        self.assertEqual(self.app.compare_combo.winfo_manager(), "pack")
        # Both controls are in the same row, with checksum directly after delete.
        siblings = self.app.delete_check.master.pack_slaves()
        self.assertGreater(siblings.index(self.app.compare_combo), siblings.index(self.app.delete_check))
        self.app.diff_records = [{"status": "更新", "path": "a.txt", "bytes": 5, "code": ">f..t......"}]
        self.app.preview_ok = True
        self.app.checked_rows.add(0)
        self.app._render_rows()
        self.app.sync_btn.configure(state="normal")
        self.app.compare_choice.set(g.COMPARE_LABELS["checksum"])
        self.app._choose_compare_mode()
        self.assertEqual(self.app.vars["compare_mode"].get(), "checksum")
        self.assertFalse(self.app.preview_ok)
        self.assertEqual(self.app.diff_records, [])
        self.assertEqual(self.app.checked_rows, set())
        self.assertEqual(str(self.app.sync_btn["state"]), "disabled")
        self.assertIn("精确比较", self.app.route_summary.get())
        self.assertTrue(self.app._save_profile())
        profiles, active, _ = g.load_profiles()
        self.assertEqual(profiles[active]["compare_mode"], "checksum")
        # Restoring a profile also restores the combobox display.
        self.app._select_profile(active)
        self.assertEqual(self.app.compare_choice.get(), g.COMPARE_LABELS["checksum"])
        self.assertEqual(self.app.vars["compare_mode"].get(), "checksum")

    def test_compare_dropdown_disabled_while_running(self):
        self.app._set_running(True)
        self.assertEqual(str(self.app.compare_combo["state"]), "disabled")
        self.app._set_running(False)
        self.assertEqual(str(self.app.compare_combo["state"]), "readonly")

    def test_direction_change_clears_stale_diff_and_updates_target(self):
        self.app.vars["local_dir"].set("/tmp/local-project")
        self.app.vars["remote_dir"].set("/srv/project")
        self.app.diff_records = [
            {"status": "新增", "path": "main.py", "bytes": 10, "code": ">f+++++++++"},
        ]
        self.app._render_rows()
        self.app.preview_ok = True
        self.app.sync_btn.configure(state="normal")
        self.app.vars["direction"].set("download")
        self.assertFalse(self.app.preview_ok)
        self.assertEqual(self.app.diff_records, [])
        self.assertEqual(len(self.app.tree.get_children()), 0)
        self.assertEqual(str(self.app.sync_btn["state"]), "disabled")
        self.assertIn("下载：", self.app.route_summary.get())
        self.assertIn("/srv/project  →  /tmp/local-project", self.app.route_summary.get())

    def test_settings_scroll_and_save_button_visible_in_small_window(self):
        self.app.geometry("850x650")
        self.app._show_settings()
        self.app.update_idletasks()
        self.app.update()
        self.assertTrue(self.app.settings_canvas.winfo_ismapped())
        # The form must be scrollable rather than hiding the exclusion rules.
        bbox = self.app.settings_canvas.bbox("all")
        self.assertGreater(bbox[3] - bbox[1], self.app.settings_canvas.winfo_height())
        self.app.settings_canvas.yview_moveto(1)
        self.app.update()
        save_back_btn = next(
            w for w in self.app.config_widgets if isinstance(w, ttk.Button) and w.cget("text") == "保存任务并返回预览"
        )
        self.assertTrue(save_back_btn.winfo_ismapped())

    def test_mouse_checkbox_selection_persists_across_filter(self):
        self.app.diff_records = [
            {"status": "新增", "path": "main.py", "bytes": 3, "code": ">f+++++++++"},
            {"status": "删除", "path": "old.py", "bytes": 0, "code": "*deleting"},
            {"status": "目录", "path": "lib/", "bytes": 4096, "code": "cd+++++++++"},
        ]
        self.app.preview_ok = True
        self.app._render_rows()
        self.app._refresh_select_controls()
        self.app._toggle_checked("0")
        self.app._toggle_checked("1")
        self.app._toggle_checked("2")
        self.assertEqual(self.app.checked_rows, {0, 1})
        self.assertEqual(self.app.tree.set("0", "checked"), "☑")
        self.app.filter_var.set("删除")
        self.app._render_rows()
        self.assertEqual(list(self.app.tree.get_children()), ["1"])
        self.app._clear_checked()
        self.assertEqual(self.app.checked_rows, set())
        self.app._check_visible()
        self.assertEqual(self.app.checked_rows, {1})
        self.assertEqual(str(self.app.selective_btn["state"]), "normal")
        self.app._invalidate(clear_preview=True)
        self.assertEqual(self.app.checked_rows, set())
        self.assertEqual(str(self.app.selective_btn["state"]), "disabled")

    def test_gui_selective_button_syncs_only_checked_and_preserves_other_files(self):
        fakebin = Path(self.tmp.name, "bin")
        fakebin.mkdir()
        fake_ssh = fakebin / "ssh"
        fake_ssh.write_text("""#!/usr/bin/env python3
import os,sys
args=sys.argv[1:]
while args and args[0].startswith('-'):
 if args[0] in ('-p','-o','-i','-l','-F'):args=args[2:]
 else:args=args[1:]
os.execv('/bin/sh',['/bin/sh','-c',' '.join(args[1:])])
""")
        fake_ssh.chmod(0o755)
        src = Path(self.tmp.name, "src")
        dst = Path(self.tmp.name, "dst")
        src.mkdir()
        dst.mkdir()
        (src / "selected.txt").write_text("new")
        (src / "not_selected.txt").write_text("do not copy")
        (dst / "old.txt").write_text("do not delete")
        self.app.vars["host"].set("localhost")
        self.app.vars["user"].set("tester")
        self.app.vars["local_dir"].set(str(src))
        self.app.vars["remote_dir"].set(str(dst))
        self.app.vars["use_delete"].set(True)
        with patch.dict(os.environ, {"PATH": str(fakebin) + os.pathsep + os.environ["PATH"]}):
            self.app.preview()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and self.app.running:
                self.app.update()
                time.sleep(0.01)
            self.app.update()
            self.assertTrue(self.app.preview_ok, self.app.output.get("1.0", "end"))
            paths = {r["path"]: i for i, r in enumerate(self.app.diff_records)}
            self.assertIn("selected.txt", paths)
            self.assertIn("old.txt", paths)
            self.app._toggle_checked(str(paths["selected.txt"]))
            self.assertEqual(len(self.app.checked_rows), 1)
            with patch.object(messagebox, "askyesno", return_value=True):
                self.app.sync_selected()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and self.app.running:
                self.app.update()
                time.sleep(0.01)
            self.app.update()
        self.assertFalse(self.app.running)
        self.assertTrue((dst / "selected.txt").exists(), self.app.output.get("1.0", "end"))
        self.assertFalse((dst / "not_selected.txt").exists())
        self.assertTrue((dst / "old.txt").exists())

    def test_live_local_preview_drives_gui_table(self):
        src = Path(self.tmp.name, "from")
        src.mkdir()
        dst = Path(self.tmp.name, "to")
        dst.mkdir()
        (src / "new.py").write_text("hello")
        (dst / "obsolete.py").write_text("old")
        command = ["rsync", "-ani", "--delete", f"--out-format={g.MARKER}|%i|%l|%n%L", f"{src}/", f"{dst}/"]
        with patch.object(gui, "build_rsync", return_value=(command, os.environ.copy())):
            self.app.preview()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (self.app.running or not self.app.preview_ok):
            self.app.update()
            time.sleep(0.02)
        self.assertTrue(self.app.preview_ok, "GUI preview should succeed")
        self.assertEqual({r["path"] for r in self.app.diff_records}, {"new.py", "obsolete.py"})
        self.assertEqual(len(self.app.tree.get_children()), 2)
        self.assertEqual(str(self.app.sync_btn["state"]), "normal")
        self.assertTrue((dst / "obsolete.py").exists())


if __name__ == "__main__":
    unittest.main()
