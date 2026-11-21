#!/usr/bin/env python3
"""Rsync GUI Pro — Linux/Tkinter SSH file sync with named profiles & diff preview.

No third-party Python packages. Requires: python3-tk, rsync, openssh-client.
Optional for SSH password authentication: sshpass.
"""
from __future__ import annotations

import codecs
import csv
import datetime as dt
import glob
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

APP_ICON_PATH = Path(__file__).with_name('rsync-gui-pro.png')

APP_DIR = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))) / 'rsync-gui'
PROFILES_FILE = APP_DIR / 'profiles.json'
OLD_CONFIG_FILE = APP_DIR / 'config.json'
LOG_DIR = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local' / 'state'))) / 'rsync-gui' / 'logs'
MARKER = '@@RSYNC_GUI_DIFF@@'
MAX_TABLE_ROWS = 20000
MAX_LOG_LINES = 3500

DEFAULT_EXCLUDES = '\n'.join([
    '.git/', '*.logs', '.vscode/', '.codex/', 'build/', 'devel/', 'install/',
    'logs/', 'log/', '.venv/', '.agents/', '__pycache__/', '*.egg-info/', 'rsync_*',
])
DEFAULT_PROFILE = {
    'direction': 'upload', 'host': '', 'user': '', 'port': '22',
    'key_file': '', 'jump_host': '', 'local_dir': '', 'remote_dir': '',
    'use_delete': False, 'compare_mode': 'quick', 'excludes': DEFAULT_EXCLUDES,
}
STATUS_ALL = ('全部', '新增', '更新', '删除', '目录', '属性', '其他')
COMPARE_LABELS = {
    'quick': '快速（大小+时间）',
    'checksum': '精确（Checksum）',
}
COMPARE_VALUES = {label: mode for mode, label in COMPARE_LABELS.items()}
SSH_HOST = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
SSH_USER = r'[A-Za-z_][A-Za-z0-9_.-]*'
SSH_PORT = r'[0-9]{1,5}'


def get_patterns(value: str) -> list[str]:
    return [s.strip() for s in value.splitlines() if s.strip() and not s.lstrip().startswith('#')]


def _read_ssh_aliases(config: Path) -> list[str]:
    # 只收集可选别名。连接时由 OpenSSH 处理 Host、Match 和各选项的优先级。
    aliases = set()
    visited = set()
    pending = [config]
    while pending:
        path = pending.pop()
        try:
            path = path.resolve()
            if path in visited or not path.is_file():
                continue
            visited.add(path)
            lines = path.read_text(encoding='utf-8', errors='replace').splitlines()
        except (OSError, RuntimeError):
            continue
        for line in lines:
            directive = re.match(r'^\s*(host|include)(?:\s*=\s*|\s+)(.*)$', line, re.I)
            if not directive:
                continue
            try:
                args = shlex.split(directive[2], comments=True)
            except ValueError:
                continue
            if directive[1].lower() == 'host':
                aliases.update(arg for arg in args if re.fullmatch(SSH_HOST, arg))
            else:
                for arg in args:
                    try:
                        # 用户配置中的相对 Include 路径以 ~/.ssh 为基准，嵌套文件也一样。
                        pattern = config.parent / Path(arg).expanduser()
                        pending.extend(Path(name) for name in glob.iglob(str(pattern)))
                    except (OSError, RuntimeError):
                        continue
    return sorted(aliases, key=lambda name: (name.casefold(), name))


def sanitized_profile(data: object) -> dict:
    result = DEFAULT_PROFILE.copy()
    if isinstance(data, dict):
        for key, default in DEFAULT_PROFILE.items():
            value = data.get(key, default)
            if isinstance(default, bool):
                result[key] = value if isinstance(value, bool) else default
            elif isinstance(value, str):
                result[key] = value
    if result['direction'] not in ('upload', 'download'):
        result['direction'] = 'upload'
    if result['compare_mode'] not in COMPARE_LABELS:
        result['compare_mode'] = 'quick'
    return result


def load_profiles() -> tuple[dict[str, dict], str, bool]:
    """Returns profiles, active name, legacy-migration flag."""
    if PROFILES_FILE.exists():
        try:
            data = json.loads(PROFILES_FILE.read_text(encoding='utf-8'))
            entries = data.get('profiles', {})
            if not isinstance(entries, dict) or not entries:
                raise ValueError('任务列表为空')
            profiles = {str(name): sanitized_profile(p) for name, p in entries.items()
                        if isinstance(name, str) and name and isinstance(p, dict)}
            if not profiles:
                raise ValueError('没有有效的任务')
            active = data.get('active', '')
            return profiles, active if active in profiles else next(iter(profiles)), False
        except (OSError, ValueError, TypeError) as e:
            raise ValueError(f'无法读取 {PROFILES_FILE}：{e}') from e
    if OLD_CONFIG_FILE.exists():
        try:
            data = json.loads(OLD_CONFIG_FILE.read_text(encoding='utf-8'))
            return {'从旧版导入': sanitized_profile(data)}, '从旧版导入', True
        except (OSError, ValueError, TypeError):
            pass
    return {'默认任务': DEFAULT_PROFILE.copy()}, '默认任务', False


def persist_profiles(profiles: dict[str, dict], active: str) -> None:
    """Atomically save non-secret configuration with mode 0600."""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    data = {'schema': 2, 'active': active, 'profiles': profiles}
    fd, filename = tempfile.mkstemp(prefix='.profiles-', suffix='.tmp', dir=APP_DIR)
    target_tmp = Path(filename)
    try:
        os.chmod(target_tmp, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(target_tmp, PROFILES_FILE)
    finally:
        try:
            target_tmp.unlink(missing_ok=True)
        except OSError:
            pass


def validate_profile(p: dict, password: str = '') -> dict:
    """Validate before invoking external commands, especially rsync remote syntax."""
    p = sanitized_profile(p)
    host, user, port = p['host'].strip(), p['user'].strip(), p['port'].strip()
    jump_host = p['jump_host'].strip()
    local, remote = p['local_dir'].strip(), p['remote_dir'].strip()
    if not host or not local or not remote:
        raise ValueError('请填写服务器地址或 SSH 别名，以及本地目录和远程目录。')
    if not re.fullmatch(SSH_HOST, host):
        raise ValueError('服务器地址只支持 IPv4、域名或 SSH 别名。')
    if user and not re.fullmatch(SSH_USER, user):
        raise ValueError('用户名包含不支持的字符。')
    if port and (not re.fullmatch(SSH_PORT, port) or not 1 <= int(port) <= 65535):
        raise ValueError('SSH 端口必须是 1～65535 的整数。')
    if jump_host:
        hops = [hop.strip() for hop in jump_host.split(',')]
        # OpenSSH 用跳板地址生成代理命令，因此只接受纯连接参数。
        for hop in hops:
            match = re.fullmatch(rf'(?:{SSH_USER}@)?{SSH_HOST}(?::({SSH_PORT}))?', hop)
            if not match or (match[1] and not 1 <= int(match[1]) <= 65535):
                raise ValueError('跳板机格式为 [用户@]主机[:端口]，多台用逗号分隔。')
        jump_host = ','.join(hops)
    if not remote.startswith('/') or remote == '/' or not re.fullmatch(r'/[A-Za-z0-9_./-]+', remote):
        raise ValueError('远程目录必须是非根目录的绝对路径，只支持字母、数字、下划线、点、- 和 /。')
    if '..' in Path(remote).parts or Path(os.path.normpath(remote)) == Path('/'):
        raise ValueError('远程目录禁止 .. 和根目录。')
    if not os.path.isabs(local) or Path(local).resolve() == Path('/'):
        raise ValueError('本地目录必须是非根目录的绝对路径。')
    if p['direction'] == 'upload' and not os.path.isdir(local):
        raise ValueError(f'本地源目录不存在：{local}')
    keyfile = p['key_file'].strip()
    if keyfile:
        key = Path(keyfile).expanduser()
        if not key.is_file():
            raise ValueError(f'SSH 私钥文件不存在：{key}')
        keyfile = str(key)
    if not shutil.which('rsync') or not shutil.which('ssh'):
        raise ValueError('缺少 rsync 或 ssh。安装：sudo apt install rsync openssh-client')
    if password and not shutil.which('sshpass'):
        raise ValueError('密码登录需要 sshpass：sudo apt install sshpass；或留空使用 SSH 密钥。')
    p.update(host=host, user=user, port=port, key_file=keyfile, jump_host=jump_host,
             local_dir=local.rstrip('/') + '/', remote_dir=remote.rstrip('/') + '/')
    return p


def ssh_argv(p: dict, password: str) -> list[str]:
    # rsync 需要无终端的协议流，并通过 SSH 提供自己的远程命令。
    ssh = ['ssh', '-T', '-o', 'RemoteCommand=none', '-o', 'ConnectTimeout=10',
           '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3']
    ssh.extend(['-o', 'BatchMode=no' if password else 'BatchMode=yes'])
    if p['port']:
        ssh.extend(['-p', p['port']])
    if p['jump_host']:
        ssh.extend(['-J', p['jump_host']])
    if p['key_file']:
        ssh.extend(['-i', p['key_file']])
    return (['sshpass', '-e'] if password else []) + ssh


def _ssh_destination(host: str, user: str) -> str:
    # 不传 user@ 前缀，OpenSSH 才能使用该别名配置的 User。
    return f'{user}@{host}' if user else host


def build_rsync(p: dict, password: str, dry_run: bool) -> tuple[list[str], dict[str, str]]:
    p = validate_profile(p, password)
    ssh = ssh_argv(p, password)
    cmd = ['rsync', '-az', '--itemize-changes', f'--out-format={MARKER}|%i|%l|%n',
           '-e', shlex.join(ssh)]
    if p['compare_mode'] == 'checksum':
        cmd.append('--checksum')
    if dry_run:
        cmd.extend(['--dry-run', '--stats'])
    else:
        cmd.append('--info=progress2')
    if p['use_delete']:
        cmd.append('--delete')
    cmd.extend('--exclude=' + pat for pat in get_patterns(p['excludes']))
    remote = f"{_ssh_destination(p['host'], p['user'])}:{p['remote_dir']}"
    if p['direction'] == 'upload':
        cmd.extend([p['local_dir'], remote])
    else:
        cmd.extend([remote, p['local_dir']])
    env = os.environ.copy()
    if password:
        env['SSHPASS'] = password
    return cmd, env


def build_remote_mkdir(p: dict, password: str) -> list[str]:
    """Only executed for real uploads after explicit confirmation."""
    p = validate_profile(p, password)
    return ssh_argv(p, password) + [_ssh_destination(p['host'], p['user']),
                                    'mkdir -p -- ' + shlex.quote(p['remote_dir'].rstrip('/'))]


def parse_diff(line: str) -> dict | None:
    if not line.startswith(MARKER + '|'):
        return None
    parts = line.split('|', 3)
    if len(parts) != 4:
        return None
    _, code, size, path = parts
    # Rsync escapes control bytes as backslash-hash-octal in --out-format.
    path = re.sub(r'\\#([0-7]{3})',
                  lambda m: chr(int(m.group(1), 8)), path)
    if not code or not path:
        return None
    if code.startswith('*deleting'):
        status = '删除'
    elif len(code) >= 2 and code[1] == 'd':
        status = '目录'
    elif '+++++++++' in code:
        status = '新增'
    elif code[0] in ('>', '<'):
        status = '更新'
    elif code[0] == '.':
        status = '属性'
    else:
        status = '其他'
    try:
        n = int(size)
    except ValueError:
        n = 0
    return {'status': status, 'path': path, 'bytes': n, 'code': code.strip()}




def selected_file_path(row: dict) -> str | None:
    """Return a safe relative file path; intentionally reject directory rows.

    The rsync preview uses %n (not %n%L), so symlinks retain their real
    path rather than the printable ' -> target' suffix.
    """
    if row.get('status') == '目录':
        return None
    path = row.get('path', '')
    if not isinstance(path, str) or not path or path.endswith('/'):
        return None
    # Reject special / ambiguous source names and un-decodable source bytes.
    if ('\x00' in path or '\ufffd' in path or any(ord(c) < 32 for c in path)
            or path.startswith('/') or '\\' in path or path in ('.', '..')):
        return None
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    return path


def build_selective_rsync(p: dict, password: str, filelist: Path,
                          delete_missing: bool = False, dry_run: bool = False):
    """rsync only explicit NUL-separated source paths; never recursive or --delete.

    For selected target-only entries, --delete-missing-args operates only on
    paths named in the file list. The normal directory-mirroring --delete is
    deliberately NEVER enabled in selective mode.
    """
    p = validate_profile(p, password)
    ssh = ssh_argv(p, password)
    cmd = ['rsync', '-az', '--no-recursive', '--no-implied-dirs',
           '--itemize-changes', f'--out-format={MARKER}|%i|%l|%n',
           '-e', shlex.join(ssh), '--from0', '--files-from=' + str(filelist)]
    if p['compare_mode'] == 'checksum':
        cmd.append('--checksum')
    if delete_missing:
        cmd.append('--delete-missing-args')
    if dry_run:
        cmd.extend(['--dry-run', '--stats'])
    else:
        cmd.append('--info=progress2')
    cmd.extend('--exclude=' + pat for pat in get_patterns(p['excludes']))
    remote = f"{_ssh_destination(p['host'], p['user'])}:{p['remote_dir']}"
    cmd.extend([p['local_dir'], remote] if p['direction'] == 'upload' else [remote, p['local_dir']])
    env = os.environ.copy()
    if password:
        env['SSHPASS'] = password
    return cmd, env


def make_selection_jobs(p: dict, password: str, selected_rows: list[dict]):
    """Return jobs and securely owned temporary file lists; caller must clean up."""
    regular, deletions = [], []
    for row in selected_rows:
        path = selected_file_path(row)
        if path is None:
            raise ValueError('选中项目包含目录或不支持的路径，请取消选择并重新预览。')
        (deletions if row['status'] == '删除' else regular).append(path)
    if not regular and not deletions:
        raise ValueError('请先勾选至少一个文件。')
    validate_profile(p, password)
    files = []
    jobs = []
    try:
        for names, deleting in ((regular, False), (deletions, True)):
            if not names:
                continue
            fd, filename = tempfile.mkstemp(prefix='rsync-gui-select-', suffix='.lst')
            path = Path(filename)
            files.append(path)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as f:
                for item in dict.fromkeys(names):
                    f.write(os.fsencode(item) + b'\x00')
            cmd, env = build_selective_rsync(p, password, path, delete_missing=deleting)
            jobs.append((cmd, env, '仅删除勾选路径' if deleting else '仅传输勾选文件'))
        return jobs, files
    except Exception:
        for path in files:
            path.unlink(missing_ok=True)
        raise


def bytes_label(n: int) -> str:
    if n < 1024:
        return f'{n} B'
    for unit in ('KB', 'MB', 'GB', 'TB', 'PB'):
        n /= 1024
        if n < 1024:
            return f'{n:.1f} {unit}'
    return f'{n:.1f} EB'


class SyncApp(tk.Tk):
    def __init__(self):
        super().__init__(className="RsyncGUIPro")
        self.title('Rsync GUI Pro · SSH 文件同步')
        self._app_icon = None
        if APP_ICON_PATH.is_file():
            try:
                self._app_icon = tk.PhotoImage(file=str(APP_ICON_PATH))
                self.iconphoto(True, self._app_icon)
            except tk.TclError:
                pass  # Missing or unsupported icon: use the window manager default.

        self.geometry('1130x830')
        self.minsize(830, 630)
        self._loading = True
        self.dirty = False
        self.q = queue.Queue()
        self.process = None
        self.stop_event = threading.Event()
        self.running = False
        self.preview_ok = False
        self.preview_signature = None
        self.diff_records = []
        self.checked_rows: set[int] = set()
        self.selection_summary = tk.StringVar(value='已勾选 0 个文件（点击文件行即可勾选）')
        self.filter_var = tk.StringVar(value='全部')
        self.search_var = tk.StringVar()
        self.status = tk.StringVar(value='就绪：配置好任务后，先点击“预览差异”。')
        self.summary = tk.StringVar(value='尚无预览数据')
        self.route_summary = tk.StringVar(value='请先配置任务中的服务器和目录。')
        self.pct = tk.DoubleVar(value=0)
        self.profile_var = tk.StringVar()
        self.vars = {
            'direction': tk.StringVar(value='upload'),
            'host': tk.StringVar(), 'user': tk.StringVar(),
            'port': tk.StringVar(value='22'), 'key_file': tk.StringVar(),
            'jump_host': tk.StringVar(),
            'local_dir': tk.StringVar(),
            'remote_dir': tk.StringVar(),
            'use_delete': tk.BooleanVar(value=False),
            'compare_mode': tk.StringVar(value='quick'),
        }
        self.password = tk.StringVar()
        self.profiles = {}
        self.active_name = ''
        self.log_lines = 0
        self.logfile = None
        self._filter_after = None
        self._drain_after_id = None
        self.config_widgets = []
        self._build()
        try:
            self.profiles, name, migrated = load_profiles()
        except ValueError as exc:
            messagebox.showerror('配置读取失败', str(exc) + '\n将以空白任务启动，原文件未修改。')
            self.profiles, name, migrated = {'默认任务': DEFAULT_PROFILE.copy()}, '默认任务', False
        self._refresh_profiles()
        self._select_profile(name)
        self._loading = False
        if migrated:
            try:
                persist_profiles(self.profiles, self.active_name)
                self.status.set('已从旧版 config.json 导入配置，原配置仍保留。')
            except OSError as exc:
                messagebox.showwarning('导入完成但保存失败', str(exc))
        self._drain_after_id = self.after(90, self._drain)
        self.protocol('WM_DELETE_WINDOW', self._on_close)

    def _build(self):
        root = ttk.Frame(self, padding=12)
        root.pack(fill='both', expand=True)
        ttk.Label(root, text='Rsync GUI Pro', font=('Sans', 17, 'bold')).pack(anchor='w')
        ttk.Label(root, text='日常同步工作台 · SSH 连接 / 目录 / 排除规则只需配置一次',
                  foreground='#555').pack(anchor='w', pady=(0, 7))

        # Keep the selected task, direction and essential safety controls in sight.
        top = ttk.Frame(root)
        top.pack(fill='x', pady=(2, 6))
        ttk.Label(top, text='同步任务').pack(side='left', padx=(0, 8))
        self.profile_combo = ttk.Combobox(top, textvariable=self.profile_var,
                                          state='readonly', width=24)
        self.profile_combo.pack(side='left', fill='x', expand=True, padx=(0, 8))
        self.profile_combo.bind('<<ComboboxSelected>>', self._switch_profile)
        self.manage_buttons = []
        for label, command in [
            ('新建', self._new_profile), ('复制', self._copy_profile),
            ('重命名', self._rename_profile), ('删除', self._delete_profile),
            ('保存任务', self._save_profile),
        ]:
            b = ttk.Button(top, text=label, command=command)
            b.pack(side='left', padx=(0, 4))
            self.manage_buttons.append(b)

        # Daily controls remain outside the settings tab. Switching direction
        # invalidates previous dry-run results so the target is never ambiguous.
        quick = ttk.LabelFrame(root, text='本次同步', padding=(10, 7))
        quick.pack(fill='x', pady=(0, 5))
        directions = ttk.Frame(quick)
        directions.pack(fill='x')
        self.direction_radios = []
        for label, value in [('↑ 本地 → 远程（上传）', 'upload'),
                             ('↓ 远程 → 本地（下载）', 'download')]:
            btn = ttk.Radiobutton(directions, text=label,
                                  variable=self.vars['direction'], value=value)
            btn.pack(side='left', padx=(0, 20))
            self.direction_radios.append(btn)
        self.settings_button = ttk.Button(directions, text='⚙ 编辑任务设置',
                                          command=self._show_settings)
        self.settings_button.pack(side='right')
        # Secondary row: safety switch followed immediately by file-comparison mode.
        # This wraps the controls intentionally so the chooser remains usable at 830px.
        comparison_controls = ttk.Frame(quick)
        comparison_controls.pack(fill='x', pady=(4, 0))
        self.delete_check = ttk.Checkbutton(comparison_controls, text='删除目标多余文件（危险）',
                                            variable=self.vars['use_delete'])
        self.delete_check.pack(side='left', padx=(0, 11))
        ttk.Label(comparison_controls, text='比较：').pack(side='left', padx=(0, 4))
        self.compare_choice = tk.StringVar(value=COMPARE_LABELS['quick'])
        self.compare_combo = ttk.Combobox(
            comparison_controls, textvariable=self.compare_choice,
            values=list(COMPARE_VALUES), state='readonly', width=19)
        self.compare_combo.pack(side='left', padx=(0, 8))
        self.compare_combo.bind('<<ComboboxSelected>>', self._choose_compare_mode)

        context = ttk.Frame(root, padding=(8, 5))
        context.pack(fill='x', pady=(0, 7))
        self.route_label = ttk.Label(context, textvariable=self.route_summary,
                                     justify='left', foreground='#334155', wraplength=1050)
        self.route_label.pack(fill='x', anchor='w')
        self.route_label.bind('<Configure>', lambda e: self.route_label.configure(
            wraplength=max(280, e.width - 20)))

        actions = ttk.Frame(root)
        actions.pack(fill='x', pady=(0, 7))
        self.preview_btn = ttk.Button(actions, text='① 预览差异', command=self.preview)
        self.preview_btn.pack(side='left', padx=(0, 8))
        self.sync_btn = ttk.Button(actions, text='② 同步全部差异', command=self.sync,
                                   state='disabled')
        self.sync_btn.pack(side='left', padx=(0, 8))
        self.cancel_btn = ttk.Button(actions, text='停止任务', command=self.cancel,
                                     state='disabled')
        self.cancel_btn.pack(side='left', padx=(0, 8))
        ttk.Button(actions, text='导出差异 CSV', command=self._export_csv).pack(side='right')
        self.progress = ttk.Progressbar(actions, mode='determinate',
                                        variable=self.pct, maximum=100, length=150)
        self.progress.pack(side='right', padx=(8, 16))

        tabs = ttk.Notebook(root)
        tabs.pack(fill='both', expand=True, pady=(0, 4))
        self.diff_tab = ttk.Frame(tabs, padding=6)
        log_tab = ttk.Frame(tabs, padding=6)
        self.settings_tab = ttk.Frame(tabs, padding=10)
        tabs.add(self.diff_tab, text='文件差异列表')
        tabs.add(log_tab, text='执行日志')
        tabs.add(self.settings_tab, text='任务设置')
        self.tabs = tabs

        filters_bar = ttk.Frame(self.diff_tab)
        filters_bar.pack(fill='x', pady=(0, 4))
        ttk.Label(filters_bar, text='状态').pack(side='left', padx=(0, 4))
        ttk.Combobox(filters_bar, textvariable=self.filter_var, values=STATUS_ALL,
                     state='readonly', width=8).pack(side='left')
        ttk.Label(filters_bar, text='路径搜索').pack(side='left', padx=(12, 4))
        ttk.Entry(filters_bar, textvariable=self.search_var).pack(side='left', fill='x', expand=True)
        selection_bar = ttk.Frame(self.diff_tab)
        selection_bar.pack(fill='x', pady=(1, 4))
        self.select_visible_btn = ttk.Button(selection_bar, text='勾选当前筛选',
                                             command=self._check_visible, state='disabled')
        self.select_visible_btn.pack(side='left', padx=(0, 5))
        self.clear_checked_btn = ttk.Button(selection_bar, text='清空勾选',
                                            command=self._clear_checked, state='disabled')
        self.clear_checked_btn.pack(side='left', padx=(0, 9))
        self.selective_btn = ttk.Button(selection_bar, text='仅同步已勾选文件',
                                        command=self.sync_selected, state='disabled')
        self.selective_btn.pack(side='left', padx=(0, 10))
        ttk.Label(selection_bar, textvariable=self.selection_summary,
                  foreground='#334155').pack(side='left')
        ttk.Label(self.diff_tab, textvariable=self.summary, foreground='#555').pack(
            anchor='w', pady=(0, 4))
        tree_area = ttk.Frame(self.diff_tab)
        tree_area.pack(fill='both', expand=True)
        tree_area.columnconfigure(0, weight=1)
        tree_area.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_area,
                                 columns=('checked', 'status', 'size', 'path', 'code', 'bytes_raw'),
                                 displaycolumns=('checked', 'status', 'size', 'path', 'code'),
                                 show='headings', selectmode='browse')
        for key, title, width, anchor in [
            ('checked', '勾选', 53, 'center'), ('status', '操作', 76, 'center'), ('size', '大小', 100, 'e'),
            ('path', '相对路径 / 文件', 560, 'w'), ('code', 'rsync 标识', 128, 'center'),
        ]:
            self.tree.heading(key, text=title, command=lambda c=key: self._sort_by(c))
            self.tree.column(key, width=width, minwidth=70, anchor=anchor,
                             stretch=(key == 'path'))
        for status, color in [
            ('删除', '#b91c1c'), ('新增', '#167c3e'), ('更新', '#165bb5'),
            ('目录', '#995600'), ('属性', '#7b3bb2'),
        ]:
            self.tree.tag_configure(status, foreground=color)
        self.tree.grid(row=0, column=0, sticky='nsew')
        sy = ttk.Scrollbar(tree_area, orient='vertical', command=self.tree.yview)
        sx = ttk.Scrollbar(tree_area, orient='horizontal', command=self.tree.xview)
        sy.grid(row=0, column=1, sticky='ns')
        sx.grid(row=1, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.tree.bind('<Button-1>', self._click_diff_row)
        self.tree.bind('<space>', self._space_diff_row)
        ttk.Label(self.diff_tab,
                  text='单击文件行勾选/取消；支持按筛选批量勾选。目录行不支持单独同步。上方“同步全部差异”不受勾选影响。',
                  foreground='#666').pack(anchor='w', pady=4)

        log_actions = ttk.Frame(log_tab)
        log_actions.pack(fill='x')
        ttk.Button(log_actions, text='保存当前日志',
                   command=self._export_log).pack(side='right', padx=4)
        ttk.Button(log_actions, text='清空窗口日志',
                   command=self._clear_log).pack(side='right', padx=4)
        self.output = scrolledtext.ScrolledText(log_tab, state='disabled',
                                                 font=('Monospace', 10), height=10)
        self.output.pack(fill='both', expand=True, pady=4)

        # Infrequently changed configuration has its own tab, freeing the
        # entire main area for the useful diff table during daily operation.
        # Scroll the settings area on smaller displays; the Save action remains
        # visible at the bottom even when the form is taller than the window.
        ttk.Label(self.settings_tab,
                  text='仅首次连接或修改项目时需要设置；完成后点击“保存任务并返回预览”。',
                  foreground='#555').pack(anchor='w', pady=(0, 7))
        config_actions = ttk.Frame(self.settings_tab)
        config_actions.pack(side='bottom', fill='x')
        settings_scroll = ttk.Frame(self.settings_tab)
        settings_scroll.pack(fill='both', expand=True, pady=(0, 6))
        canvas_bg = ttk.Style().lookup('TFrame', 'background') or '#f0f0f0'
        settings_canvas = tk.Canvas(settings_scroll, background=canvas_bg,
                                    borderwidth=0, highlightthickness=0)
        settings_scrollbar = ttk.Scrollbar(settings_scroll, orient='vertical',
                                          command=settings_canvas.yview)
        settings_canvas.configure(yscrollcommand=settings_scrollbar.set)
        settings_canvas.pack(side='left', fill='both', expand=True)
        settings_scrollbar.pack(side='right', fill='y')
        settings_body = ttk.Frame(settings_canvas)
        settings_window = settings_canvas.create_window(
            (0, 0), window=settings_body, anchor='nw')
        settings_body.bind('<Configure>', lambda _e: settings_canvas.configure(
            scrollregion=settings_canvas.bbox('all')))
        settings_canvas.bind('<Configure>', lambda e: settings_canvas.itemconfigure(
            settings_window, width=e.width))
        self.settings_canvas = settings_canvas

        conn = ttk.LabelFrame(settings_body, text='SSH 连接', padding=8)
        conn.pack(fill='x', pady=(0, 8))
        for c in (1, 3):
            conn.columnconfigure(c, weight=1)
        ttk.Label(conn, text='服务器 / SSH 别名').grid(row=0, column=0, sticky='w', padx=4, pady=3)
        self.host_combo = ttk.Combobox(conn, textvariable=self.vars['host'],
                                       postcommand=self._refresh_ssh_aliases)
        self.host_combo.grid(row=0, column=1, sticky='ew', padx=4)
        self.host_combo.bind('<<ComboboxSelected>>', self._choose_ssh_alias)
        self.config_widgets.append(self.host_combo)
        self._field(conn, 'SSH 用户', 'user', 0, 2)
        self._field(conn, 'SSH 端口', 'port', 1, 0)
        ttk.Label(conn, text='密码（不保存）').grid(row=1, column=2,
                                              sticky='w', padx=4, pady=3)
        pwd_entry = ttk.Entry(conn, textvariable=self.password, show='*')
        pwd_entry.grid(row=1, column=3, sticky='ew', padx=4)
        self.config_widgets.append(pwd_entry)
        ttk.Label(conn, text='私钥文件（可选）').grid(row=2, column=0,
                                                  sticky='w', padx=4, pady=3)
        key_entry = ttk.Entry(conn, textvariable=self.vars['key_file'])
        key_entry.grid(row=2, column=1, columnspan=2, sticky='ew', padx=4)
        self.config_widgets.append(key_entry)
        key_btn = ttk.Button(conn, text='选择私钥', command=self._browse_key)
        key_btn.grid(row=2, column=3, sticky='w', padx=4)
        self.config_widgets.append(key_btn)
        self._field(conn, '跳板机（可选）', 'jump_host', 3, 0)
        ttk.Label(conn, text='例如 jump 或 ops@bastion:2222，多台用逗号分隔。',
                  foreground='#666').grid(row=3, column=2, columnspan=2, sticky='w', padx=4)
        ttk.Label(conn, text='可从下拉框选择 ~/.ssh/config 的别名。用户、端口、私钥和跳板机留空时继承 SSH 配置。',
                  foreground='#666').grid(row=4, column=0, columnspan=4,
                                           sticky='w', padx=4)

        paths = ttk.LabelFrame(settings_body, text='本地 / 远程目录', padding=8)
        paths.pack(fill='x', pady=(0, 8))
        paths.columnconfigure(1, weight=1)
        ttk.Label(paths, text='本地目录').grid(row=0, column=0, sticky='w', padx=4, pady=3)
        local_entry = ttk.Entry(paths, textvariable=self.vars['local_dir'])
        local_entry.grid(row=0, column=1, sticky='ew', padx=4)
        self.config_widgets.append(local_entry)
        local_btn = ttk.Button(paths, text='浏览', command=self._browse_local)
        local_btn.grid(row=0, column=2, padx=4)
        self.config_widgets.append(local_btn)
        ttk.Label(paths, text='远程目录').grid(row=1, column=0, sticky='w', padx=4, pady=3)
        remote_entry = ttk.Entry(paths, textvariable=self.vars['remote_dir'])
        remote_entry.grid(row=1, column=1, sticky='ew', padx=4)
        self.config_widgets.append(remote_entry)
        ttk.Label(paths, text='例如 /root/hil-serl',
                  foreground='#777').grid(row=1, column=2, padx=4)

        filters = ttk.LabelFrame(settings_body,
                                 text='排除规则（每行一个 rsync 模式；# 开头为注释）',
                                 padding=8)
        filters.pack(fill='x', pady=(0, 8))
        self.exclude_text = scrolledtext.ScrolledText(filters, height=7,
                                                       font=('Monospace', 10), undo=True)
        self.exclude_text.pack(fill='both', expand=True)
        self.exclude_text.bind('<<Modified>>', self._changed_excludes)
        self.config_widgets.append(self.exclude_text)

        save_back_btn = ttk.Button(config_actions, text='保存任务并返回预览',
                                   command=self._save_and_return)
        save_back_btn.pack(side='right', padx=(8, 0))
        self.config_widgets.append(save_back_btn)
        ttk.Button(config_actions, text='返回差异列表',
                   command=lambda: self.tabs.select(self.diff_tab)).pack(side='right')

        ttk.Label(root, textvariable=self.status).pack(anchor='w', pady=(4, 0))
        for var in self.vars.values():
            var.trace_add('write', self._changed_value)
        self.password.trace_add('write', lambda *_: self._invalidate(clear_preview=True)
                                if not self._loading else None)
        self.filter_var.trace_add('write', self._schedule_filter)
        self.search_var.trace_add('write', self._schedule_filter)

    def _choose_compare_mode(self, _event=None):
        mode = COMPARE_VALUES.get(self.compare_choice.get(), 'quick')
        self.vars['compare_mode'].set(mode)
        if mode == 'checksum':
            self.status.set('已选择精确比较：将读取两端文件内容计算校验和，预览可能较慢。')
        else:
            self.status.set('已选择快速比较：根据文件大小和修改时间判断是否传输。')

    def _refresh_ssh_aliases(self):
        self.host_combo.configure(values=_read_ssh_aliases(Path.home() / '.ssh' / 'config'))

    def _choose_ssh_alias(self, _event=None):
        # 切换到别名时清除旧连接的覆盖项，避免沿用原任务的用户、端口或凭据。
        for field in ('user', 'port', 'key_file', 'jump_host'):
            self.vars[field].set('')
        self.password.set('')

    def _show_settings(self):
        self.tabs.select(self.settings_tab)

    def _save_and_return(self):
        if self._save_profile():
            self.tabs.select(self.diff_tab)

    def _update_route_summary(self):
        p = self._settings()
        host = p['host'].strip() or '未设置主机'
        endpoint = _ssh_destination(host, p['user'].strip())
        if port := p['port'].strip():
            endpoint += f':{port}'
        if jump_host := p['jump_host'].strip():
            endpoint += f'（经 {jump_host}）'
        local = p['local_dir'].strip() or '（未设置）'
        remote = p['remote_dir'].strip() or '（未设置）'
        direction = p['direction']
        source, target = (local, remote) if direction == 'upload' else (remote, local)
        count = len(get_patterns(p['excludes']))
        safeguard = '⚠ 删除目标多余文件已开启' if p['use_delete'] else '不删除目标多余文件'
        compare_text = ('精确比较（Checksum）' if p['compare_mode'] == 'checksum'
                        else '快速比较（时间戳）')
        self.route_summary.set(
            f'{endpoint}   ·   排除 {count} 条规则   ·   {safeguard}   ·   {compare_text}\n'
            f'{"上传" if direction == "upload" else "下载"}：{source}  →  {target}'
        )
        self.route_label.configure(foreground='#b91c1c' if p['use_delete'] else '#334155')

    def _field(self, frame, label, var, row, col):
        ttk.Label(frame, text=label).grid(row=row, column=col, sticky='w', padx=4, pady=3)
        entry = ttk.Entry(frame, textvariable=self.vars[var])
        entry.grid(row=row, column=col + 1, sticky='ew', padx=4)
        self.config_widgets.append(entry)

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
        for iid in self.tree.get_children(''):
            idx = int(iid)
            self.tree.set(iid, 'checked', '☐' if selected_file_path(self.diff_records[idx]) else '—')
        self.sync_btn.configure(state='disabled')
        if clear_preview and self.diff_records:
            self.diff_records.clear()
            self.tree.delete(*self.tree.get_children())
            self.summary.set('设置已修改，请重新预览差异。')

    def _settings(self) -> dict:
        result = {name: var.get() for name, var in self.vars.items()}
        result['excludes'] = self.exclude_text.get('1.0', 'end-1c')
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
        self.compare_choice.set(COMPARE_LABELS[profile['compare_mode']])
        self.password.set('')
        self.exclude_text.delete('1.0', 'end')
        self.exclude_text.insert('1.0', profile['excludes'])
        self.exclude_text.edit_modified(False)
        self.dirty = False
        self._loading = False
        self._invalidate(clear_preview=True)
        self._update_route_summary()
        self.status.set(f'已载入任务：{name}（密码不保存，需要时请重新输入）')

    def _store_current(self):
        self.profiles[self.active_name] = self._settings()

    def _save_profile(self):
        if self.running:
            return False
        self._store_current()
        try:
            persist_profiles(self.profiles, self.active_name)
        except OSError as e:
            messagebox.showerror('保存失败', str(e))
            return False
        self.dirty = False
        self.status.set(f'任务已保存：{self.active_name} → {PROFILES_FILE}')
        return True

    def _prompt_unsaved(self):
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel('任务尚未保存', f'是否保存“{self.active_name}”的修改？', default='yes')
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
            persist_profiles(self.profiles, self.active_name)
        except OSError as exc:
            messagebox.showwarning('保存当前选择失败', str(exc))

    def _ask_name(self, title, initial=''):
        name = simpledialog.askstring(title, '请输入任务名称：', initialvalue=initial, parent=self)
        if name is None:
            return None
        name = name.strip()
        if not name or len(name) > 80 or any(c in name for c in '/\\\n\r'):
            messagebox.showerror('名称错误', '任务名称不能为空、不能超过 80 字，且不能包含 /、\\ 或换行。')
            return None
        if name in self.profiles:
            if name == initial and name == self.active_name:
                return None  # unchanged rename is a no-op
            messagebox.showerror('名称重复', '该任务名称已存在。')
            return None
        return name

    def _new_profile(self):
        if self.running or not self._prompt_unsaved():
            return
        name = self._ask_name('新建任务')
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
        name = self._ask_name('复制任务', self.active_name + '-副本')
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
        name = self._ask_name('重命名任务', old)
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
            messagebox.showinfo('无法删除', '至少保留一个任务，可以新建任务后再删除。')
            return
        if not messagebox.askyesno('删除任务', f'确认删除任务“{self.active_name}”？\n不会删除任何实际文件。', default='no'):
            return
        self.profiles.pop(self.active_name)
        self._refresh_profiles()
        self._select_profile(next(iter(self.profiles)))
        self._save_profile()

    def _browse_local(self):
        cur = self.vars['local_dir'].get()
        path = filedialog.askdirectory(parent=self, initialdir=cur if os.path.isdir(cur) else str(Path.home()))
        if path:
            self.vars['local_dir'].set(path)

    def _browse_key(self):
        path = filedialog.askopenfilename(parent=self, title='选择 SSH 私钥')
        if path:
            self.vars['key_file'].set(path)

    def _clear_log(self):
        self.output.configure(state='normal')
        self.output.delete('1.0', 'end')
        self.output.configure(state='disabled')
        self.log_lines = 0

    def _log(self, text):
        self.output.configure(state='normal')
        self.output.insert('end', text + '\n')
        self.log_lines += 1
        if self.log_lines > MAX_LOG_LINES:
            self.output.delete('1.0', '501.0')
            self.log_lines -= 500
        self.output.see('end')
        self.output.configure(state='disabled')
        if self.logfile:
            try:
                self.logfile.write(text + '\n')
                self.logfile.flush()
            except OSError:
                pass

    def _start_log(self, title):
        self._end_log()
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            now = dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            basename = re.sub(r'[^A-Za-z0-9_-]', '_', self.active_name)[:32] or 'task'
            path = LOG_DIR / f'{now}_{basename}.log'
            self.logfile = path.open('x', encoding='utf-8')
            os.chmod(path, 0o600)
            self._log(f'========== {title} · {dt.datetime.now().isoformat(timespec="seconds")} ==========')
            self._log(f'任务：{self.active_name}；日志路径：{path}')
        except OSError as exc:
            self.logfile = None
            self._log(f'⚠ 无法写入历史日志：{exc}')

    def _end_log(self):
        if self.logfile:
            try:
                self.logfile.close()
            except OSError:
                pass
        self.logfile = None

    def _export_log(self):
        path = filedialog.asksaveasfilename(parent=self, title='保存当前窗口日志', defaultextension='.log', filetypes=[('日志', '*.log'), ('文本', '*.txt')])
        if path:
            try:
                Path(path).write_text(self.output.get('1.0', 'end-1c'), encoding='utf-8')
                self.status.set(f'日志已导出：{path}')
            except OSError as exc:
                messagebox.showerror('导出失败', str(exc))

    def _export_csv(self):
        if not self.diff_records:
            messagebox.showinfo('没有差异', '请先完成一次同步预览（或预览结果为空）。')
            return
        path = filedialog.asksaveasfilename(parent=self, title='导出全部预览差异', defaultextension='.csv', filetypes=[('CSV', '*.csv')])
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as file:
                writer = csv.writer(file)
                writer.writerow(['已勾选', '操作', '大小(B)', '相对路径', 'rsync标识'])
                for idx, rec in enumerate(self.diff_records):
                    # Avoid spreadsheet formula execution when a filename begins with =, +, -, @.
                    name = rec['path']
                    if name.lstrip()[:1] in ('=', '+', '-', '@'):
                        name = "'" + name
                    writer.writerow(['是' if idx in self.checked_rows else '否', rec['status'], rec['bytes'], name, rec['code']])
            self.status.set(f'已导出 {len(self.diff_records)} 条差异：{path}')
        except OSError as exc:
            messagebox.showerror('导出失败', str(exc))

    def _set_running(self, value):
        self.running = value
        self.preview_btn.configure(state='disabled' if value else 'normal')
        self.cancel_btn.configure(state='normal' if value else 'disabled')
        for w in self.manage_buttons:
            w.configure(state='disabled' if value else 'normal')
        for w in self.config_widgets + self.direction_radios + [self.delete_check, self.settings_button]:
            w.configure(state='disabled' if value else 'normal')
        self.compare_combo.configure(state='disabled' if value else 'readonly')
        self.profile_combo.configure(state='disabled' if value else 'readonly')
        self.sync_btn.configure(state='disabled')
        self._refresh_select_controls()

    def preview(self):
        if self.running:
            return
        profile = self._settings()
        password = self.password.get()
        try:
            cmd, env = build_rsync(profile, password, dry_run=True)
        except ValueError as exc:
            messagebox.showerror('配置错误', str(exc))
            return
        self._invalidate()
        signature = self._signature()
        self.diff_records = []
        self.tree.delete(*self.tree.get_children())
        self.summary.set('正在扫描...')
        self.pct.set(0)
        self.stop_event.clear()
        self._set_running(True)
        self.status.set('正在预览：不会传输或删除文件...')
        self._start_log('预览差异')
        self._log('执行：' + shlex.join(cmd))
        self.tabs.select(self.diff_tab)
        self._worker_start(cmd, env, mode='preview', signature=signature)

    def sync(self):
        if self.running or not self.preview_ok or self.preview_signature != self._signature():
            messagebox.showwarning('需要预览', '任务内容已改变或预览未成功，请重新预览。')
            return
        profile = self._settings()
        password = self.password.get()
        target = profile['remote_dir'] if profile['direction'] == 'upload' else profile['local_dir']
        device = '远程服务器' if profile['direction'] == 'upload' else '本地电脑'
        deletes = sum(1 for row in self.diff_records if row['status'] == '删除')
        warning = ('\n\n⚠ 已启用 --delete：目标端额外文件会被删除。' if profile['use_delete'] else '')
        compare_info = COMPARE_LABELS[profile['compare_mode']]
        msg = (f'目标：{device}\n目录：{target}\n比较方式：{compare_info}\n\n'
               f'预览发现 {len(self.diff_records)} 项变化，其中删除 {deletes} 项。'
               f'{warning}\n\n文件在预览后仍可能发生变化，是否执行真实同步？')
        if not messagebox.askyesno('确认执行同步', msg, default='no'):
            return
        try:
            cmd, env = build_rsync(profile, password, dry_run=False)
        except ValueError as exc:
            messagebox.showerror('配置错误', str(exc))
            return
        self._invalidate()
        self.pct.set(0)
        self.stop_event.clear()
        self._set_running(True)
        self.status.set('正在执行同步...')
        self._start_log('正式同步')
        self._log('执行：' + shlex.join(cmd))
        self.tabs.select(self.diff_tab)
        self._worker_start(cmd, env, mode='sync', signature=None, profile=profile, password=password)

    def _update_checked_summary(self):
        count = len(self.checked_rows)
        deletes = sum(1 for i in self.checked_rows
                      if i < len(self.diff_records) and self.diff_records[i]['status'] == '删除')
        self.selection_summary.set(f'已勾选 {count} 项' + (f'（删除 {deletes}）' if deletes else '')
                                   + ' · 筛选不会清除已勾选项目')

    def _refresh_select_controls(self):
        can_choose = self.preview_ok and not self.running
        self.select_visible_btn.configure(state='normal' if can_choose else 'disabled')
        self.clear_checked_btn.configure(state='normal' if can_choose and self.checked_rows else 'disabled')
        self.selective_btn.configure(state='normal' if can_choose and self.checked_rows else 'disabled')

    def _toggle_checked(self, iid: str):
        if self.running or not self.preview_ok or not self.tree.exists(iid):
            return
        idx = int(iid)
        if selected_file_path(self.diff_records[idx]) is None:
            self.status.set('目录行或特殊路径不能单独同步，请勾选具体文件。')
            return
        if idx in self.checked_rows:
            self.checked_rows.remove(idx)
        else:
            self.checked_rows.add(idx)
        self.tree.set(iid, 'checked', '☑' if idx in self.checked_rows else '☐')
        self.tree.focus(iid)
        self.tree.selection_set(iid)
        self._update_checked_summary()
        self._refresh_select_controls()

    def _click_diff_row(self, event):
        if self.tree.identify_region(event.x, event.y) not in ('cell', 'tree'):
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle_checked(iid)
            return 'break'

    def _space_diff_row(self, _event):
        iid = self.tree.focus()
        if iid:
            self._toggle_checked(iid)
            return 'break'

    def _check_visible(self):
        if self.running or not self.preview_ok:
            return
        for iid in self.tree.get_children(''):
            idx = int(iid)
            if selected_file_path(self.diff_records[idx]) is not None:
                self.checked_rows.add(idx)
                self.tree.set(iid, 'checked', '☑')
        self._update_checked_summary()
        self._refresh_select_controls()

    def _clear_checked(self):
        if self.running or not self.preview_ok:
            return
        self.checked_rows.clear()
        for iid in self.tree.get_children(''):
            self.tree.set(iid, 'checked', '☐' if selected_file_path(self.diff_records[int(iid)]) else '—')
        self._update_checked_summary()
        self._refresh_select_controls()

    def sync_selected(self):
        if self.running or not self.preview_ok or self.preview_signature != self._signature():
            messagebox.showwarning('需要重新预览', '请先完成差异预览，再选择文件。')
            return
        selected = [self.diff_records[i] for i in sorted(self.checked_rows)]
        if not selected:
            messagebox.showinfo('未选择文件', '请在差异表中点击文件行进行勾选。')
            return
        profile = self._settings()
        password = self.password.get()
        target = profile['remote_dir'] if profile['direction'] == 'upload' else profile['local_dir']
        deletes = sum(row['status'] == '删除' for row in selected)
        # Selection is explicit: display affected paths, not only a count.
        names = '\n'.join('  • ' + rec['path'] for rec in selected[:15])
        more = f'\n  …其余 {len(selected) - 15} 项' if len(selected) > 15 else ''
        msg = (f'仅执行以下 {len(selected)} 个已勾选项目（删除 {deletes} 个）：\n\n{names}{more}'
               f'\n\n目标目录：{target}\n比较方式：{COMPARE_LABELS[profile["compare_mode"]]}'
               '\n不会运行全量 --delete；只有勾选的删除文件会被尝试删除。'
               '\n文件可能在预览后发生变化，是否继续？')
        if not messagebox.askyesno('确认仅同步已勾选文件', msg, default='no'):
            return
        try:
            jobs, temp_paths = make_selection_jobs(profile, password, selected)
        except (ValueError, OSError) as exc:
            messagebox.showerror('无法创建同步清单', str(exc))
            return
        self._invalidate()
        self.pct.set(0)
        self.stop_event.clear()
        self._set_running(True)
        self.status.set(f'准备同步 {len(selected)} 个指定文件...')
        self._start_log('选择性同步')
        self._log(f'明确勾选 {len(selected)} 项，含删除 {deletes} 项；禁用全量 --delete。')
        for job_cmd, _, stage in jobs:
            self._log(f'{stage}：' + shlex.join(job_cmd))
        self.tabs.select(self.diff_tab)
        self._worker_start(None, None, mode='selective', signature=None, profile=profile,
                           password=password, selective_jobs=jobs, temp_paths=temp_paths)

    def _worker_start(self, cmd, env, mode, signature, profile=None, password='',
                      selective_jobs=None, temp_paths=None):
        def worker():
            p = None
            try:
                if mode in ('sync', 'selective'):
                    validated = validate_profile(profile, password)
                    if validated['direction'] == 'upload':
                        mkdir_cmd = build_remote_mkdir(profile, password)
                        self.q.put(('log', '检查 / 创建远程目标目录...'))
                        mk_env = env if mode == 'sync' else selective_jobs[0][1]
                        p = subprocess.Popen(mkdir_cmd, env=mk_env, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, start_new_session=True)
                        self.process = p
                        buf = p.communicate()[0].decode('utf-8', errors='replace')
                        if p.returncode != 0:
                            raise RuntimeError(f'创建远程目录失败（退出码 {p.returncode}）：{buf.strip()}')
                    else:
                        if self.stop_event.is_set():
                            raise RuntimeError('任务已取消')
                        Path(validated['local_dir']).mkdir(parents=True, exist_ok=True)
                jobs = selective_jobs if mode == 'selective' else [(cmd, env, '')]
                for stage_index, (job_cmd, job_env, stage) in enumerate(jobs, start=1):
                    if self.stop_event.is_set():
                        raise RuntimeError('任务已取消')
                    if mode == 'selective':
                        self.q.put(('log', f'阶段 {stage_index}/{len(jobs)}：{stage}'))
                    p = subprocess.Popen(job_cmd, env=job_env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, bufsize=0, start_new_session=True)
                    self.process = p
                    decoder = codecs.getincrementaldecoder('utf-8')('replace')
                    remaining = ''
                    rows_batch = []
                    last_pct = -1

                    def on_line(line):
                        nonlocal last_pct
                        line = line.strip('\x00')
                        if not line:
                            return
                        if mode == 'preview':
                            rec = parse_diff(line)
                            if rec is not None:
                                rows_batch.append(rec)
                                if len(rows_batch) >= 200:
                                    self.q.put(('rows', rows_batch.copy()))
                                    rows_batch.clear()
                                return
                        else:
                            if line.startswith(MARKER + '|'):
                                return
                            match = re.search(r'(?<!\d)(\d{1,3})%(?!\d)', line)
                            if match:
                                pct = min(100, int(match.group(1)))
                                if pct != last_pct:
                                    self.q.put(('progress', pct))
                                    last_pct = pct
                                if re.search(r'^\s*[\d,.]+\s+\d+%\s+', line):
                                    return
                        self.q.put(('log', line))

                    while True:
                        chunk = p.stdout.read(4096)
                        if not chunk:
                            break
                        remaining += decoder.decode(chunk)
                        parts = re.split(r'[\r\n]', remaining)
                        remaining = parts.pop()
                        for line in parts:
                            on_line(line)
                        if len(remaining) > 65536:
                            on_line(remaining[:65536])
                            remaining = remaining[65536:]
                    remaining += decoder.decode(b'', final=True)
                    if remaining:
                        on_line(remaining)
                    p.stdout.close()
                    if rows_batch:
                        self.q.put(('rows', rows_batch))
                    code = p.wait()
                    if code != 0 or self.stop_event.is_set():
                        self.q.put(('done', mode, signature, code, self.stop_event.is_set()))
                        return
                self.q.put(('done', mode, signature, 0, self.stop_event.is_set()))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.process = None
                for filename in temp_paths or ():
                    try:
                        filename.unlink(missing_ok=True)
                    except OSError:
                        pass
        threading.Thread(target=worker, daemon=True).start()

    def _drain(self):
        try:
            for _ in range(180):
                try:
                    msg = self.q.get_nowait()
                except queue.Empty:
                    break
                kind = msg[0]
                if kind == 'log':
                    self._log(msg[1])
                elif kind == 'rows':
                    self.diff_records.extend(msg[1])
                    if self.logfile:
                        try:
                            self.logfile.writelines(
                                f"{r['status']} | {r['bytes']} B | {r['path']} | {r['code']}\n"
                                for r in msg[1]
                            )
                            self.logfile.flush()
                        except OSError:
                            pass
                    self.summary.set(f'预览中：已扫描到 {len(self.diff_records)} 项变化...')
                elif kind == 'progress':
                    self.pct.set(msg[1])
                    self.status.set(f'正在同步... {msg[1]}%（rsync 估算）')
                elif kind == 'done':
                    _, mode, signature, code, cancelled = msg
                    self._set_running(False)
                    self._log(f'退出码：{code}' + ('（用户取消）' if cancelled else ''))
                    self._end_log()
                    if mode == 'preview':
                        self._render_rows()
                        self._update_summary()
                    if mode == 'preview' and code == 0 and not cancelled and signature == self._signature():
                        self.preview_ok = True
                        self.preview_signature = signature
                        self.sync_btn.configure(state='normal')
                        self._refresh_select_controls()
                        self.status.set(f'预览成功：共 {len(self.diff_records)} 项变化。核对后可执行同步。')
                    elif mode in ('sync', 'selective') and code == 0 and not cancelled:
                        self.pct.set(100)
                        self.status.set('同步完成。建议再次预览以核对状态。')
                    else:
                        self._invalidate()
                        self.status.set('任务已取消。' if cancelled else f'任务失败（退出码 {code}），请查看日志。')
                elif kind == 'error':
                    self._set_running(False)
                    self._invalidate()
                    self._log('错误：' + msg[1])
                    self._end_log()
                    self.status.set('任务失败或被取消，请查看日志。')
        finally:
            if self.winfo_exists():
                self._drain_after_id = self.after(90, self._drain)

    def _update_summary(self):
        counts = Counter(row['status'] for row in self.diff_records)
        texts = [f'合计 {len(self.diff_records)}']
        texts.extend(f'{name} {counts[name]}' for name in STATUS_ALL[1:] if counts[name])
        if len(self.diff_records) > MAX_TABLE_ROWS:
            texts.append(f'（每次最多展示 {MAX_TABLE_ROWS} 行，可导出完整 CSV）')
        self.summary.set('  ·  '.join(texts))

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
            if status != '全部' and row['status'] != status:
                continue
            if query and query not in row['path'].casefold():
                continue
            if count >= MAX_TABLE_ROWS:
                break
            checked = ('☑' if idx in self.checked_rows else '☐') if selected_file_path(row) else '—'
            self.tree.insert('', 'end', iid=str(idx), values=(checked, row['status'], bytes_label(row['bytes']), row['path'], row['code'], row['bytes']),
                             tags=(row['status'],))
            count += 1
        if self.diff_records and (status != '全部' or query):
            self.status.set(f'当前筛选显示 {count} 行（最多 {MAX_TABLE_ROWS} 行），全部预览 {len(self.diff_records)} 行。')

    def _sort_by(self, column):
        values = [(self.tree.set(node, column), node) for node in self.tree.get_children('')]
        if not values:
            return
        rev = getattr(self, '_sort_state', (None, False))
        reverse = not rev[1] if rev[0] == column else False
        if column == 'size':
            def key(item):
                return int(self.tree.set(item[1], 'bytes_raw'))
        else:
            def key(item):
                return item[0].casefold()
        values.sort(key=key, reverse=reverse)
        for index, (_, node) in enumerate(values):
            self.tree.move(node, '', index)
        self._sort_state = (column, reverse)

    def cancel(self):
        if not self.running:
            return
        self.stop_event.set()
        p = self.process
        if p is not None and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass
        self._log('已请求停止任务...')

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
            messagebox.showwarning('同步正在运行', '请先点击“停止任务”并等待程序显示任务结束。')
            return
        if not self._prompt_unsaved():
            return
        self._end_log()
        self.destroy()


if __name__ == '__main__':
    SyncApp().mainloop()
