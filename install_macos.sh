#!/usr/bin/env bash
# Build a user-local macOS app; Python and rsync remain external dependencies.
set -euo pipefail
if [[ "$(uname -s)" != Darwin ]]; then
  echo '此安装脚本仅用于 macOS。' >&2
  exit 1
fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
PYTHON="${PYTHON_BIN:-$(command -v python3)}"
"$PYTHON" - "$HERE" <<'PY'
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

def fail(message):
    sys.exit(message)

if sys.version_info < (3, 10):
    fail('需要 Python 3.10 或更新版本。可用 PYTHON_BIN=/完整路径/python3 bash install_macos.sh 指定解释器。')
try:
    import tkinter
    root = tkinter.Tk()
    root.withdraw()
    root.destroy()
except Exception as exc:
    fail(f'当前 Python 无法启动 Tkinter，请安装配套的 Tkinter 后重试：{exc}')
source = Path(sys.argv[1])
if not (source / 'rsync_gui_pro.py').is_file() or not (source / 'rsync_gui/__init__.py').is_file():
    fail('源码不完整，请保留 rsync_gui_pro.py 和 rsync_gui 目录。')
rsync = shutil.which('rsync')
if not rsync or not shutil.which('ssh'):
    fail('需要 rsync 和 ssh，请安装后重试。')
version = subprocess.check_output([rsync, '--version'], text=True)
match = re.search(r'rsync\s+version\s+(\d+)\.(\d+)\.(\d+)', version)
if not match or tuple(map(int, match.groups())) < (3, 1, 0):
    fail(f'需要 rsync 3.1.0 或更新版本，当前使用 {rsync}。请安装新版 rsync 并将其加入 PATH。')
subprocess.run([sys.executable, '-B', '-c', 'import rsync_gui_pro'], cwd=source, check=True)
applications = Path.home() / 'Applications'
applications.mkdir(exist_ok=True)
app = applications / 'Rsync GUI Pro.app'
with tempfile.TemporaryDirectory(prefix='rsync-gui-macos-', dir=applications) as tmp:
    bundle = Path(tmp) / app.name
    contents = bundle / 'Contents'
    resources = contents / 'Resources'
    macos = contents / 'MacOS'
    resources.mkdir(parents=True)
    macos.mkdir()
    shutil.copy2(source / 'rsync_gui_pro.py', resources)
    shutil.copytree(source / 'rsync_gui', resources / 'rsync_gui',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    plist = dict(CFBundleName='Rsync GUI Pro', CFBundleDisplayName='Rsync GUI Pro',
                 CFBundleIdentifier='local.rsync-gui-pro', CFBundleVersion='1',
                 CFBundleShortVersionString='1.0', CFBundlePackageType='APPL',
                 CFBundleExecutable='RsyncGUIPro', NSHighResolutionCapable=True)
    icon = source / 'rsync-gui-pro.png'
    if icon.is_file():
        shutil.copy2(icon, resources)
        iconset = Path(tmp) / 'AppIcon.iconset'
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                name = f'icon_{size}x{size}' + ('@2x' if scale == 2 else '') + '.png'
                subprocess.run(['/usr/bin/sips', '-z', str(size * scale), str(size * scale),
                                str(icon), '--out', str(iconset / name)],
                               check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['/usr/bin/iconutil', '-c', 'icns', str(iconset),
                        '-o', str(resources / 'AppIcon.icns')], check=True)
        plist['CFBundleIconFile'] = 'AppIcon.icns'
    with (contents / 'Info.plist').open('wb') as out:
        plistlib.dump(plist, out)
    # Finder does not inherit the terminal's PATH. Preserve validated tool paths.
    tool_path = os.pathsep.join(dict.fromkeys([str(Path(rsync).parent),
                                '/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin', '/usr/sbin', '/sbin']))
    launcher = macos / 'RsyncGUIPro'
    launcher.write_text('''#!/bin/bash
set -eu
RESOURCES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export PATH=''' + shlex.quote(tool_path) + '''
mkdir -p "$HOME/Library/Logs/Rsync GUI Pro"
exec >>"$HOME/Library/Logs/Rsync GUI Pro/launch.log" 2>&1
cd "$RESOURCES"
exec ''' + shlex.quote(sys.executable) + ''' -B "$RESOURCES/rsync_gui_pro.py"
''')
    launcher.chmod(0o755)
    if app.is_symlink():
        fail(f'{app} 是符号链接，已取消安装。')
    if app.exists():
        try:
            with (app / 'Contents/Info.plist').open('rb') as old:
                previous = plistlib.load(old)
        except (OSError, plistlib.InvalidFileException, ValueError):
            fail(f'无法识别 {app}，已取消覆盖。')
        if not isinstance(previous, dict) or previous.get('CFBundleIdentifier') != plist['CFBundleIdentifier']:
            fail(f'{app} 的应用标识不匹配，已取消覆盖。')
        # Swap atomically so the temporary directory only cleans up the old
        # bundle after a successful upgrade.
        import ctypes
        swap = ctypes.CDLL(None, use_errno=True).renamex_np
        swap.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        RENAME_SWAP = 0x00000002
        if swap(os.fsencode(bundle), os.fsencode(app), RENAME_SWAP) != 0:
            fail(f'更新失败，旧版已保留：{os.strerror(ctypes.get_errno())}')
    else:
        bundle.rename(app)
print(f'安装完成：{app}\n在 Finder 中打开应用后，可右击程序坞图标 → 选项 → 在程序坞中保留。')
print('此应用依赖安装时选定的 Python/Tkinter 和 rsync，请保留这些依赖。')
PY
