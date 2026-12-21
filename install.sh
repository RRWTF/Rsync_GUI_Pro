#!/usr/bin/env bash
# User-level installation of Rsync GUI Pro (no root privileges required).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

check_dependencies() {
  local bin
  if [[ ! -f "$HERE/rsync_gui_pro.py" || ! -f "$HERE/rsync_gui/__init__.py" ]]; then
    echo "源码不完整，请保留 rsync_gui_pro.py 和 rsync_gui 目录。" >&2
    exit 1
  fi
  for bin in "$@" rsync ssh; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "缺少依赖：$bin。请按 README 中的平台说明安装。" >&2
      exit 1
    fi
  done
}

install_linux() {
  local TARGET="$HOME/.local/share/rsync-gui-pro"
  local APPS="$HOME/.local/share/applications"
  local PYTHON
  check_dependencies python3
  # Prefer Ubuntu's Tk build and use the same interpreter in the desktop session.
  PYTHON="$(command -v python3)"
  if [[ -x /usr/bin/python3 ]] && (cd "$HERE" && /usr/bin/python3 -B -c 'import tkinter, rsync_gui_pro') 2>/dev/null; then
    PYTHON=/usr/bin/python3
  fi
  PYTHON="$("$PYTHON" -B -c 'import sys; print(sys.executable)')"
  if ! "$PYTHON" -c 'import tkinter' >/dev/null 2>&1; then
    echo "缺少 Python Tkinter。Ubuntu 请安装：sudo apt install python3-tk" >&2
    exit 1
  fi
  if ! (cd "$HERE" && "$PYTHON" -B -c 'import rsync_gui_pro'); then
    echo "无法加载程序模块，请确认源码完整后重新安装。" >&2
    exit 1
  fi
  mkdir -p "$TARGET/rsync_gui" "$APPS"
  install -m 0755 "${HERE}/rsync_gui_pro.py" "${TARGET}/rsync_gui_pro.py"
  install -m 0644 "${HERE}"/rsync_gui/*.py "${TARGET}/rsync_gui/"
  if [[ -f "${HERE}/rsync-gui-pro.png" ]]; then
    install -m 0644 "${HERE}/rsync-gui-pro.png" "${TARGET}/rsync-gui-pro.png"
  fi
  cat > "${APPS}/rsync-gui-pro.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Rsync GUI Pro
Name[zh_CN]=Rsync 图形化同步工具
Comment=SSH rsync files with task profiles and diff preview
Exec="${PYTHON}" "${TARGET}/rsync_gui_pro.py"
Terminal=false
Icon=${TARGET}/rsync-gui-pro.png
Categories=Utility;FileTools;
StartupNotify=true
StartupWMClass=RsyncGUIPro
EOF
  chmod 0644 "${APPS}/rsync-gui-pro.desktop"
  echo "安装完成。可在应用菜单搜索“Rsync GUI Pro”或运行："
  echo "\"${PYTHON}\" \"${TARGET}/rsync_gui_pro.py\""
  echo "注意：若使用 SSH 密码验证，还需要：sudo apt install sshpass"
}

install_macos() {
  export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
  local PYTHON="${PYTHON_BIN:-python3}"
  check_dependencies "$PYTHON"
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
    fail('需要 Python 3.10 或更新版本。可用 PYTHON_BIN=/完整路径/python3 bash install.sh 指定解释器。')
try:
    import tkinter
    root = tkinter.Tk()
    root.withdraw()
    root.destroy()
except Exception as exc:
    fail(f'当前 Python 无法启动 Tkinter，请安装配套的 Tkinter 后重试：{exc}')
source = Path(sys.argv[1])
rsync = shutil.which('rsync')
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
}

main() {
  case "$(uname -s)" in
    Darwin) install_macos ;;
    Linux)  install_linux ;;
    *) echo "仅支持 macOS 和 Linux 桌面系统。" >&2; exit 1 ;;
  esac
}

main
