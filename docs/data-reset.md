# 初始化桌宠数据

需要从默认养成状态重新开始时，使用项目自带的离线脚本。
它直接删除运行数据库及其 WAL/SHM、旧 JSON 存档和记忆索引；邮箱库保留账号表并清空邮件内容和同步进度。下次启动由应用自动建表，
无需手工清表或执行数据库迁移。删除旧文件也会释放 checkpoint 数据库占用的空间。

## 使用

在项目根目录、已安装项目运行依赖的 Python 环境中执行：

```powershell
# 默认仅显示待删除路径，不修改数据
python scripts/data/reset_project_data.py

# 先退出托盘中的桌宠，并停止控制台、记忆、语音等后台服务，再执行
python scripts/data/reset_project_data.py --apply

# 重新运行；数据库、记忆和存档自动建立
python main.py
```

桌宠退出后 GPT-SoVITS 可能仍在后台运行；有服务未停时脚本会报告端口或 PID 并拒绝执行，
不会替你终止进程。Windows 独立系统提醒任务仍存在时也会停止清理；请按提醒记录核实任务名、启动命令与脚本归属后取消，避免误删其他项目。自定义端口的服务也应自行退出。清理期间不要启动控制台或其他后台任务。

执行前，把需要保留的聊天、邮件、记忆和作品备份到**项目 `data/` 之外**；
`data/backups/` 也在清理范围内。脚本不自动创建备份，`--apply` 删除的数据无法通过脚本撤销。
如果中途因文件被其他程序占用而失败，停止占用后重新执行即可，脚本支持重复运行。

## 清理与保留范围

| 范围 | 行为 |
| --- | --- |
| `data/` | 删除运行数据库、存档及备份、记忆卡与派生索引、会话、通知、提醒、用量账本、上传头像副本、语音作品和测量产物等运行数据 |
| `data/mail.db` | 保留邮箱连接配置和加密授权码；清空邮件缓存、发件记录、待通知记录及同步游标，并压缩数据库 |
| `assets/uploads/`、`assets/avatars/uploads/` | 删除聊天附件、生成图片/视频及用户上传头像 |
| `assets/tts_cache/`、`app/assets/tts_cache/` | 删除合成语音缓存 |
| `logs/`、根目录 `crash.log*` | 删除日志和崩溃记录 |
| 根目录旧 `reminders.json` / `reminders.db*`、`save.json` / `save.bak.json`、`memory.json`、`chat_history.json` | 删除旧版运行存档，避免迁移时重新导入 |
| `config.yaml`、`settings.json`、`mcp_servers.yaml`、`.env` | 保留 API key、模型参数及界面偏好；仅清除指向已删除上传头像的失效引用 |
| `data/companion_config.yaml`、`data/README.md`、`data/.gitkeep` | 保留本地养成参数覆盖和目录说明 |
| `data/character_selection.yaml`、`data/foods.json`、`data/works.json`、`data/app_registry.json`、`data/live2d_scenes/` | 保留当前角色、自定义食物与工作定义、应用映射及模型场景配置 |
| `characters/`、`models/`、`voice/`、Live2D 素材、预设头像、GPT-SoVITS 整合包 | 保留角色、模型、参考音频及安装环境 |

初始化后聊天、记忆、养成经验和运行记录从零开始；默认状态及初始数值仍由配置定义。
界面位置、主题和账号连接配置会保留。已从邮件服务器同步的历史邮件，在下次收件时可能再次同步；
远端邮箱和 ActivityWatch 的数据库不属于桌宠数据，脚本不会删除它们。

## 旧家目录存档与自定义路径

旧版本可能在 `~/.desktop-pet/` 保存过数据。默认保留这份独立存档；如需一并清理：

```powershell
# 先预览两处路径
python scripts/data/reset_project_data.py --include-home-save
# 确认后执行，仅额外删除 save.json 和 save.bak.json
python scripts/data/reset_project_data.py --include-home-save --apply
```

脚本始终保留/创建项目 `data/` 及配置的存档父目录，避免存档路径因父目录缺失而回退到家目录。
它会检查 `config.yaml`、养成配置及当前环境的 `DESKTOP_PET_DATA_DIR`、
`DESKTOP_PET_MEMORY_DIR`；若数据路径落在预定清理目录以外，会拒绝执行并给出路径，
请单独处理该位置或恢复默认配置。独立服务命令行传入的 `--data-dir` / `--trace-db`，
以及在其他终端设置的环境变量，需要自行核对。

遇到符号链接或 Windows 目录联接时，脚本拒绝清理，防止沿链接误删其他项目或模型目录。
