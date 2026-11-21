#!/usr/bin/env bash
# User-level installation of Rsync GUI Pro (no root privileges required).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HOME}/.local/share/rsync-gui-pro"
APPS="${HOME}/.local/share/applications"

if [[ ! -f "${HERE}/rsync_gui_pro.py" ]]; then
  echo "未找到 rsync_gui_pro.py；请把安装脚本与 Python 文件放在同一目录。" >&2
  exit 1
fi
for bin in python3 rsync ssh; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "缺少依赖：${bin}。Ubuntu 请安装：sudo apt install python3 python3-tk rsync openssh-client" >&2
    exit 1
  fi
done
if ! python3 -c 'import tkinter' >/dev/null 2>&1; then
  echo "缺少 Python Tkinter。Ubuntu 请安装：sudo apt install python3-tk" >&2
  exit 1
fi
mkdir -p "$TARGET" "$APPS"
install -m 0755 "${HERE}/rsync_gui_pro.py" "${TARGET}/rsync_gui_pro.py"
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
Exec=python3 "${TARGET}/rsync_gui_pro.py"
Terminal=false
Icon=${TARGET}/rsync-gui-pro.png
Categories=Utility;FileTools;
StartupNotify=true
StartupWMClass=RsyncGUIPro
EOF
chmod 0644 "${APPS}/rsync-gui-pro.desktop"
echo "安装完成。可在应用菜单搜索“Rsync GUI Pro”或运行："
echo "python3 \"${TARGET}/rsync_gui_pro.py\""
echo "注意：若使用 SSH 密码验证，还需要：sudo apt install sshpass"
