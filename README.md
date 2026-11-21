# Rsync GUI Pro

面向 Linux 桌面的 SSH 文件同步工具，使用 Python Tkinter、rsync 和 OpenSSH，无第三方 Python 包依赖。

- 管理多个同步任务，支持上传和下载。
- 同步前预览差异，支持搜索、筛选、排序和 CSV 导出。
- 同步全部差异，或只同步勾选的文件。
- 支持大小与修改时间比较、Checksum 内容比较，以及自定义排除规则。
- 支持 SSH 跳板机、`~/.ssh/config` 别名和密钥或密码认证，提供进度显示、停止任务和历史日志。

当前版本作为首次公开发布，功能清单见 [首次发布说明](RELEASE_NOTES.md)。

## 安装与启动

需要 Linux 图形桌面，以及可通过 SSH 登录的远程服务器。Ubuntu 安装依赖：

```bash
sudo apt update
sudo apt install python3 python3-tk rsync openssh-client
```

仅使用密码认证时，还需安装 `sshpass`：

```bash
sudo apt install sshpass
```

下载源码并解压，在项目目录直接运行：

```bash
python3 rsync_gui_pro.py
```

也可以安装到当前用户的应用菜单，无需 sudo：

```bash
bash install_rsync_gui_pro.sh
```

请保留源码目录结构，将安装脚本、`rsync_gui_pro.py`、`rsync_gui/` 目录和图标放在一起。安装脚本不安装系统依赖。

## 使用

1. 新建任务，在“任务设置”中选择 SSH 别名或填写服务器地址，再填写本地目录和远程目录。按需填写 SSH 用户名、端口、私钥和跳板机，并调整排除规则。
2. 首次连接前，建议在终端验证连接及主机指纹。使用别名可运行 `ssh 别名`，手动配置跳板机可运行 `ssh -J ops@bastion:2222 user@server`，目标有自定义端口时加 `-p 端口`。
3. 选择上传或下载方向，保存任务，点击 **① 预览差异**。
4. 核对目标目录与差异后，点击 **② 同步全部差异**；若只处理部分文件，点击文件行勾选，再点击 **仅同步已勾选文件**，确认后执行。

**“同步全部差异”不受勾选状态影响。** 搜索和筛选不会清除已勾选文件；修改任务配置或重新预览会清空勾选。

默认按文件大小和修改时间比较。需要识别大小、时间相同但内容不同的文件时，选择“精确（Checksum）”；它会读取两端文件内容，耗时更长。修改比较方式后需重新预览。

### SSH 别名与跳板机

- “服务器 / SSH 别名”下拉框列出 `~/.ssh/config` 及其 `Include` 文件中的具体 `Host` 别名。选中后清空之前填写的用户、端口、私钥、密码和跳板机，让 OpenSSH 按别名读取 `HostName`、`User`、`Port`、`IdentityFile`、`ProxyJump` 等设置。也可手动输入别名，清空需要从配置继承的字段。
- 手动指定跳板机时，填写配置中的跳板机别名或 `用户@主机:端口`，用户和端口可省略。多跳按经过顺序填写，如 `jump1,ops@jump2:2222`。预览、全量同步、勾选同步和远程目录创建使用同一条 SSH 路由。
- 跳板机通过自己的 SSH 配置或 ssh-agent 认证。若在 GUI 中填写目标机密码，请让每一台跳板机使用密钥并在其 SSH 配置中设 `BatchMode yes`，避免跳板机认证提示被 `sshpass` 当成目标机的密码提示。
- 如果在程序外修改了 SSH 配置，请重新预览再同步。

## 注意事项

- **删除目标多余文件默认关闭。** 开启后，上传会删除远程目标端多余文件，下载会删除本地目标端多余文件。重要数据请先备份，并用测试目录验证。
- 单次同步只执行一个方向，不提供自动双向同步、实时监控或冲突解决。预览不是快照，执行前文件仍可能变化；停止任务也不会回滚已写入的文件。
- 使用前检查排除规则，避免漏传需要的文件。排除项默认也受保护，不会被全量删除操作清除。
- 指定文件同步只处理清单中的文件，不执行全量删除；目录不能单独勾选，必要的父目录仍可能被创建。含控制字符、反斜杠或无法解码字符等不支持的路径不能勾选。
- 远程目录仅支持 ASCII 字母、数字、下划线、点、连字符和斜杠，且禁止根目录及 `..` 路径段；主机地址暂不支持 IPv6。
- 密码不保存到配置文件，但会通过环境变量传给 `sshpass`。日志和 CSV 可能包含服务器信息及文件路径，分享前请脱敏。
- 差异表最多显示当前筛选结果的前 20,000 条，完整结果可导出 CSV 或查看历史预览日志。进度为 rsync 估算值。

## 配置与卸载

默认文件位置如下；配置和日志目录分别支持 `XDG_CONFIG_HOME`、`XDG_STATE_HOME`。

| 内容         | 默认路径                                            |
| ------------ | --------------------------------------------------- |
| 任务配置     | `~/.config/rsync-gui/profiles.json`                 |
| 历史日志     | `~/.local/state/rsync-gui/logs/`                    |
| 安装目录     | `~/.local/share/rsync-gui-pro/`                     |
| 菜单快捷方式 | `~/.local/share/applications/rsync-gui-pro.desktop` |

任务配置和历史日志创建权限为 `0600`。重新运行安装脚本可更新程序；替换源码目录中的 `rsync-gui-pro.png` 后重新安装可更换图标。

卸载程序：

```bash
rm -f ~/.local/share/applications/rsync-gui-pro.desktop
rm -rf ~/.local/share/rsync-gui-pro
```

上述命令保留任务配置和历史日志。

## 项目结构与测试

- `rsync_gui_pro.py` 是启动入口，`rsync_gui/app.py` 管理主窗口状态和操作流程，`layout.py` 构建界面。
- `profiles.py` 读写任务配置，`ssh.py` 读取 SSH 别名和构造连接参数，`commands.py` 校验任务并构造 rsync 命令。
- `runner.py` 执行命令、管理进程和临时清单，`diff.py` 解析差异及检查勾选路径，`reports.py` 处理历史日志和 CSV 导出。

在 Linux 图形桌面运行：

```bash
python3 -m unittest -v test_rsync_gui_pro.py
```

无桌面环境需安装 `xvfb` 和 `xauth`，然后运行：

```bash
xvfb-run -a python3 -m unittest -v test_rsync_gui_pro.py
```

测试覆盖配置读写、SSH 别名解析与跳板命令构建、路径验证、本地 rsync 传输和 GUI 操作。SSH 传输测试使用本地模拟器，不能替代真实远程 SSH 验证。
