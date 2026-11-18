# CLAUDE.md —— 桌宠项目约定

给 AI 助手和新人看的仓库说明。**改代码前先读这一份。**

## 这是什么

Windows 桌面宠物（PyQt5/PySide6，Qt 兼容层在 `app/core/qt/qt_compat.py`）。
桌宠住在桌面右下角，会说话（LLM 对话 + TTS + 语音识别）、会养成
（体力/饱食/口渴/心情/等级）、会玩游戏（五子棋 / 中国象棋 / 狼人杀），
还能收发邮件、设提醒闹钟、看活动记录。
控制台（设置面板）是一个**独立的 FastAPI 进程**，跑在 `127.0.0.1:8766`。

## 常用命令

```bash
# 跑测试（默认跳 slow 用例）
python -m pytest tests/ -q

# 跑全部用例（含耗时 / 多线程边界的 slow）
python -m pytest tests/ -q --run-slow

# 调真实模型 / 联网端到端
python -m pytest tests/ -q --run-real-models

# 静态检查
python -m ruff check app memory_sidecar scripts tests

# 端到端功能自检（CI 门禁之一）
python scripts/verify_features.py --no-gui

# 工具清单对账（live registry vs 文档 / 风险表，CI 门禁之一）
python scripts/check_tool_docs.py
```

Windows 上跑测试需要 `QT_QPA_PLATFORM=offscreen`（`conftest.py` 里的
`qapp` fixture 会自己设）。

## 分层规则（当前结构）

采用按功能组织的单仓结构，参考 agent-service 的 `agents / modules / infra / core`。

```
app/agents/runtime/  Agent 执行、预算、会话、追踪
app/agents/llm/      LLM 客户端、价格与用量
app/agents/prompting/ 提示词、技能与输出策略
app/agents/memory/   记忆客户端与分区
app/agents/tools/    工具注册表与实现
app/modules/pet/     养成状态、状态管理、食物目录
app/modules/chat/    聊天记录、表情包
app/modules/mail/    邮件 content / secret / service / router
app/modules/appearance/  头像 service / router
app/modules/notifications/  通知存储
app/modules/reminders/      提醒服务
app/modules/voice/    TTS / ASR
app/modules/games/    小游戏规则
app/modules/console/  FastAPI 控制台及 static/ 页面（前后端一起）
app/infra/           MCP、Live2D / sprite 渲染、截图等外部适配
app/core/            configuration / platform / network / persistence / qt
app/ui/              Qt 视图与控制器；widgets、games、chat_window 细分
app/mcp/             已保存 python -m 命令的兼容入口，不放业务实现
config/examples/     初始化配置样例
scripts/windows/     Windows 辅助脚本
```

依赖方向：`ui / router → agents / service → infra / repository`；`core` 提供公共设施。
UI 不许直接 import `app.agents.tools._*` 私有实现，工具目录不许依赖 Qt。
跨模块优先使用公开接口，新增代码按功能归位，不再往 core 堆业务。
具体目录和迁移映射见 `docs/architecture.md`。

## 不能破坏的不变量

这几条都有测试锁着，改动前先想清楚：

1. **文件白名单只有一份实现** —— `app/agents/tools/_filesearch.py::safe_roots`。
   别在别的模块再写一套路径包含判断（用 `is_under_any`，别用 `str.startswith`）。
2. **出网要走加固路径** —— `app/core/network/public_http.py::public_stream`
   （DNS 全解析、只留公网地址、钉 IP、逐跳校验重定向）。不要用裸
   `urlopen` / `requests.get` 抓用户给的 URL。
3. **工具风险表是单一真源** —— `app/agents/tools/_risk.py::TOOL_RISK_LEVEL`，
   危险工具还要在 `app/agents/runtime/agent.py::DANGEROUS_TOOLS` 登记。
   改工具清单要同步 `docs/tools-reference.md` 与
   `.agents/skills/desktop-pet-tool-usage/SKILL.md`（`check_tool_docs.py` 会拦）。
4. **schema 的值域由工具自己收** —— 工具自己会夹取 / 认多种写法的
   （`set_volume` 越界要夹取并说明，`set_wifi` 的 `enable` 认 `"false"`），
   这类工具标了 `strict_args=False`，注册表就只校验结构。
   `parameters` 里的 min/max/enum 仍然是**给模型看的提示**，别当运行时约束。
5. **prompt 组装只有一个入口** —— `app/agents/prompting/prompt_layer.py::build_system_prompt`，
   两套 agent 后端共用，`tests/prompting/test_backend_parity.py` 锁字节一致。
6. **`characters/style-guide.md` 逐字不改** —— prompt 里要原样包含。
7. **工具目录（`app/agents/tools/`）不许 import Qt** ——
   `scripts/check_tool_docs.py` 会断言 import 之后 `sys.modules` 里没有 pyqt/pyside。
8. **Windows DLL 顺序** —— `app/core/platform/msvc_runtime.py` 要在 PyQt5 之前预加载
   系统 MSVC 运行时，否则 chromadb 原生扩展会 access violation 崩整个进程。

## 写代码的约定

- 注释写「为什么」，不写「做了什么」。中文注释与代码同风格。
- 面向用户的文案（工具返回值、报错）是中文，且要**如实**：
  做不到就说做不到，别让模型以为成功了。
- 新增依赖要进 `requirements/runtime.in`（运行时）或 `dev.in`（仅开发），
  锁文件用 `uv pip compile` 重新生成，不要手改 `.lock`。
- 提交前跑：`pytest tests/ -q` + `ruff check` + `verify_features.py --no-gui`。
- 提交信息用一句中文概括这次改了什么（不写「fix:」这类前缀）。
- `docs/` 会公开到 GitHub，只放项目介绍、使用、配置、架构、部署及维护指南。
  计划、审查、验收、性能测量原始数据和一次性修复记录统一放
  `docs/Develop/`（本地忽略，不提交）；公开索引不链接这些本地记录。

## 别动的东西

- `assets/live2d/`、`models/`、`voice/`、`GPT-SoVITS-v2pro-*` 是本地大文件，
  不入库，也别在重构里动它们。
- `config.yaml`（含真实 API Key）、`settings.json`、`mcp_servers.yaml`
  是本机配置，已在 `.gitignore` 里，改动别提交。
- `docs/demo/core.js` 是 `app/modules/pet/state.py`（PetState）的 JS 版实现，
  改了 Python 那份要同步它。
