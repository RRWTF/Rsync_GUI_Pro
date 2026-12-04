"""在后台执行 rsync，解析输出并管理子进程和临时文件。"""

from __future__ import annotations

import codecs
import os
import re
import signal
import subprocess
import threading
from contextlib import nullcontext
from pathlib import Path
from queue import Queue

from .commands import build_remote_mkdir, validate_profile
from .diff import MARKER, parse_diff


class SyncRunner:
    """! @brief 在后台运行命令，通过队列把事件交给 Tk 主线程。"""

    def __init__(self, events: Queue):
        self._events = events
        self._process = None
        self._stop_event = threading.Event()

    def start(self, cmd, env, mode, signature, profile=None, password="", selective_jobs=None, temp_paths=None):
        """! @brief 启动一次任务，收到结束事件后可再次调用。

        @param signature 随预览结果返回，用于确认任务设置未变化。
        @param temp_paths 交由后台任务在结束前清理的文件清单。
        """
        self._stop_event.clear()
        threading.Thread(
            target=self._run,
            daemon=True,
            args=(cmd, env, mode, signature, profile, password, selective_jobs, temp_paths),
        ).start()

    def cancel(self):
        """! @brief 停止当前进程组，使 rsync 和它启动的 SSH 一同收到信号。"""
        self._stop_event.set()
        process = self._process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass

    def _run(self, cmd, env, mode, signature, profile, password, selective_jobs, temp_paths):
        try:
            if mode in ("sync", "selective"):
                validated = validate_profile(profile, password)
                bridge = validated["direction"] == "remote" and validated["remote_route"] == "bridge"
                if validated["direction"] in ("upload", "remote") and not bridge:
                    mk_env = env if mode == "sync" else selective_jobs[0][1]
                    mkdir_cmd = build_remote_mkdir(profile, mk_env.get("SSHPASS", password))
                    self._events.put(("log", "检查 / 创建远程目标目录..."))
                    p = subprocess.Popen(
                        mkdir_cmd, env=mk_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
                    )
                    self._process = p
                    buf = p.communicate()[0].decode("utf-8", errors="replace")
                    if p.returncode != 0:
                        raise RuntimeError(f"创建远程目录失败（退出码 {p.returncode}）：{buf.strip()}")
                elif validated["direction"] == "download":
                    if self._stop_event.is_set():
                        raise RuntimeError("任务已取消")
                    Path(validated["local_dir"]).mkdir(parents=True, exist_ok=True)
            jobs = selective_jobs if mode == "selective" else [(cmd, env, "")]
            for stage_index, (job_cmd, job_env, stage) in enumerate(jobs, start=1):
                if self._stop_event.is_set():
                    raise RuntimeError("任务已取消")
                if mode == "selective":
                    self._events.put(("log", f"阶段 {stage_index}/{len(jobs)}：{stage}"))
                # 远程 rsync 从 SSH 标准输入读取清单，清单文件始终由本机管理。
                filelist = (
                    temp_paths[stage_index - 1].open("rb")
                    if mode == "selective" and profile["direction"] == "remote" and profile.get("remote_route", "bridge") == "direct"
                    else nullcontext(None)
                )
                with filelist as stdin:
                    p = subprocess.Popen(
                        job_cmd,
                        env=job_env,
                        stdin=stdin,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        bufsize=0,
                        start_new_session=True,
                    )
                self._process = p
                decoder = codecs.getincrementaldecoder("utf-8")("replace")
                remaining = ""
                rows_batch = []
                last_pct = -1

                def on_line(line):
                    nonlocal last_pct
                    line = line.strip("\x00")
                    if not line:
                        return
                    if mode == "preview":
                        rec = parse_diff(line)
                        if rec is not None:
                            rows_batch.append(rec)
                            if len(rows_batch) >= 200:
                                self._events.put(("rows", rows_batch.copy()))
                                rows_batch.clear()
                            return
                    else:
                        if line.startswith(MARKER + "|"):
                            return
                        match = re.search(r"(?<!\d)(\d{1,3})%(?!\d)", line)
                        if match:
                            pct = min(100, int(match.group(1)))
                            if pct != last_pct:
                                self._events.put(("progress", pct))
                                last_pct = pct
                            if re.search(r"^\s*[\d,.]+\s+\d+%\s+", line):
                                return
                    self._events.put(("log", line))

                while True:
                    chunk = p.stdout.read(4096)
                    if not chunk:
                        break
                    remaining += decoder.decode(chunk)
                    parts = re.split(r"[\r\n]", remaining)
                    remaining = parts.pop()
                    for line in parts:
                        on_line(line)
                    if len(remaining) > 65536:
                        on_line(remaining[:65536])
                        remaining = remaining[65536:]
                remaining += decoder.decode(b"", final=True)
                if remaining:
                    on_line(remaining)
                p.stdout.close()
                if rows_batch:
                    self._events.put(("rows", rows_batch))
                code = p.wait()
                if code != 0 or self._stop_event.is_set():
                    break
            else:
                code = 0
            result = ("done", mode, signature, code, self._stop_event.is_set())
        except Exception as exc:
            result = ("error", str(exc))
        finally:
            self._process = None
            for filename in temp_paths or ():
                try:
                    filename.unlink(missing_ok=True)
                except OSError:
                    pass

        # 界面收到结束事件后可以立即启动下一次任务，因此先释放本次任务资源。
        self._events.put(result)
