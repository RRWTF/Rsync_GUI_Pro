#!/usr/bin/env bash
# User-level installation of Rsync GUI Pro (no root privileges required).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HOME}/.local/share/rsync-gui-pro"
APPS="${HOME}/.local/share/applications"

if [[ ! -f "${HERE}/rsync_gui_pro.py" || ! -f "${HERE}/rsync_gui/__init__.py" ]]; then
  echo "程序源码不完整；请把启动脚本和 rsync_gui 目录与安装脚本放在一起。" >&2
  exit 1
fi
for bin in python3 rsync ssh; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "缺少依赖：${bin}。Ubuntu 请安装：sudo apt install python3 python3-tk rsync openssh-client" >&2
    exit 1
  fi
done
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
