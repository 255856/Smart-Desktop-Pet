# 项目架构

2026-11-17 起按功能组织源码，参考 `Insurance/agent-service` 的 `agents / modules / infra / core`。桌面视图与控制台前端仍在同一仓库，不引入独立前端工程或构建工具。

```text
app/
  main.py                  桌面应用装配、生命周期
  agents/
    runtime/               Agent 执行、会话、预算、追踪
    llm/                   LLM 客户端、价格、用量、视觉
    prompting/             提示词、技能、输出策略
    memory/                记忆客户端与分区
    tools/                 工具注册表、风险规则与实现（不依赖 Qt）
  modules/
    pet/                   PetState、状态管理、物品与养成
    chat/                  ChatStore、表情包
    reminders/             提醒服务
    mail/                  content.py / secret.py / service.py / router.py
    appearance/            头像 service.py / router.py
    notifications/         通知 repository.py
    voice/                 TTS、ASR、语音任务
    games/                 游戏规则
    console/               FastAPI 控制台及路由、统计读取
      static/              HTML、CSS、JS，与后端一起维护
  infra/
    rendering/             sprite、Live2D、WebEngine 桥与 SDK
    mcp/                   MCP 协议、内置服务
    screenshot.py          系统截图适配
  core/
    configuration/         配置文件、设置服务和持久化设置
    platform/              Windows 系统适配与单实例
    network/               本机及公网 HTTP
    persistence/           保存、恢复
    qt/                    Qt 兼容层、主题、托盘与 WebEngine 环境
  ui/                      桌宠视图与控制器
    widgets/               通用窗口控件
    games/                 小游戏窗口
    chat_window/           聊天视图、流式、语音、渲染与后台 worker
  eval/                    决策评测
  mcp/                     旧 python -m 命令兼容入口
memory_sidecar/            独立记忆进程，JSON 记忆卡为真值
config/examples/           首次启动所用的配置示例
scripts/windows/           Windows 辅助启动脚本
```

## 依赖与归属

`ui / router → agents / service → infra / repository`。`core` 提供公共能力，新增邮件、头像等业务代码放进对应功能模块。跨模块调用公开接口，不从 UI 导入工具私有实现。只为实际需求增加 service、repository、schemas 文件。

Agent 的 lightweight 与 standard 后端继续共用提示词、工具风险表、执行预算和输出过滤。控制台作为独立 FastAPI 进程运行，通过本机控制端口操作桌宠，通过记忆 sidecar 的 HTTP 接口读取记忆；UI 状态修改必须在 Qt 主线程进行。

控制台的「流式输出」打开时，聊天气泡随着可见文本增量增长，TTS 准备不阻塞文字；关闭时等模型结束后再显示正文。回复仍走同一条最终清洗与持久化路径。聊天窗口的相关代码分别位于 `reply_stream.py`、`voice.py` 和 `rendering.py`。

Live2D 的 Python 渲染器通过本机 HTTP 服务提供桥页面与模型资源，通过 WebChannel 发送回调。头部和眼睛跟踪输入在 motion 更新后、物理计算前写入；眼睛比头部更快跟上目标，物理链继续驱动身体。此次只改渲染逻辑，不改模型、动作文件或贴图。

## 旧目录映射

| 旧位置 | 当前位置 |
|---|---|
| `app/brain/` | `app/agents/` |
| `app/engine/tools/` | `app/agents/tools/` |
| `app/engine/state*.py`、`works.py` | `app/modules/pet/` |
| `app/engine/chat_store.py`、`stickers.py` | `app/modules/chat/` |
| `app/engine/reminder.py` | `app/modules/reminders/service.py` |
| `app/engine/screenshot.py` | `app/infra/screenshot.py` |
| `app/core/mail_*.py`、`app/web/mail.py` | `app/modules/mail/` |
| `app/core/notifications.py` | `app/modules/notifications/repository.py` |
| `app/web/` | `app/modules/console/` |
| `app/voice/`、`app/games/` | `app/modules/voice/`、`app/modules/games/` |
| `app/animation/` | `app/infra/rendering/` |
| `app/mcp/` | `app/infra/mcp/`，保留三个旧命令入口 |

源码、测试、开发脚本、示例配置和当前文档中的引用已同步。旧 `python -m app.mcp.filesystem_server`、`activitywatch_server`、`voice_server` 命令仍可启动，已保存的本机 MCP 配置无需修改。控制台开发入口改为 `python -m app.modules.console.dashboard`；桌面入口仍为 `python main.py`。

## 日志与本机数据

日志统一包含时间、级别、服务、模块和消息；异常保留堆栈。终端支持颜色时使用颜色，文件使用普通 UTF-8。桌面应用、控制台、记忆服务分别写入 `logs/pet.log`、`logs/dashboard.log`、`logs/memory.log`，按 2 MB 保留三份轮转备份。原生崩溃转储写到 `logs/crash.log`。后台子进程原始输出保存在 `logs/*-console.log`，记忆进程原始输出为 `logs/memory_sidecar.log`。正常 HTTP 轮询和第三方调试输出不刷屏。

`data/`、`assets/`、`models/`、`voice/`、本机配置及已有数据库继续使用原位置。配置路径、聊天记录和记忆库没有随源码目录迁移。新增头像统一转成 256×256 PNG，保存在 `assets/avatars/uploads/`；聊天和控制台使用同一份头像来源和文件版本信息。

## 验证

```powershell
$env:QT_QPA_PLATFORM='offscreen'
python -m pytest tests/ -q
python -m ruff check app memory_sidecar scripts tests
python scripts/verify_features.py --no-gui
python scripts/check_tool_docs.py
npm --prefix tests/browser ci
npm --prefix tests/browser test
```

浏览器行为检查需要开发环境的 `jsdom`，它不属于应用运行依赖。安装后常规 pytest 也会执行这些检查。
测试的功能分组、真实模型开关和手动脚本说明见 [tests/README.md](../tests/README.md)。
