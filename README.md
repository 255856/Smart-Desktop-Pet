# 桌面宠物 · Smart Desktop Pet

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org)
[![PyQt5](https://img.shields.io/badge/UI-PyQt5%2BWebEngine-41CD52?logo=qt&logoColor=white)](https://riverbankcomputing.com)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-pytest-brightgreen?logo=pytest)](tests/)

[Live2D 在线 Demo](https://255856.github.io/Smart-Desktop-Pet/) · [文档索引](docs/README.md) · [快速上手](docs/quickstart.md)

> 一个住在桌面上的 AI 伙伴：会记住你、主动搭话、调用工具、跟你下棋。

## 它能做什么

| | |
|---|---|
| **聊天** | 统一 LangChain / LangGraph· 流式回复 · 工具执行详情 · 图片附件、语音条和表情包 |
| **记忆** | 独立 sidecar（向量 + BM25 + 精排）· 自我认知 / 价值观 / 程序性分区 |
| **主动** | 定时冒泡：按记忆 / 最近对话 / 你在做什么 / 自己的念头轮换选话题 |
| **工具** | 78 个（68 个内置 + 10 个基础 MCP 工具；可额外接入 MCP 服务） |
| **小型项目** | LangGraph 规划、分步执行、文件回读、脚本验收与有限修复；复用 LangChain 工具与权限 |
| **养成** | 等级 / 心情 / 饱食 / 好感度 —— 状态会真的影响它怎么答你 |
| **游戏** | 五子棋 / 中国象棋 / 狼人杀 |
| **控制台** | 今日概览、历史会话、用量与执行追踪、记忆、邮件收发、提醒和设置 |

## 状态自适应闭环

每轮请求冻结心情、饱食、好感和等级快照，同一策略约束工具权限、执行预算及主动搭话。状态只能收紧原有权限，高好感不免除危险操作确认；父子任务共用预算。

执行结果由真实工具证据结算：完整任务成功获得经验，闲聊仅有小额每日限量互动反馈；取消、等待确认、用户拒绝及策略拦截不扣状态。结算回执和配额与状态一起保存，影响下一轮决策。控制台可以追溯状态版本、命中规则、预算和结果。这是可解释的规则机制，离线消融用于验证闭环，不代表已证明真实模型能力或长期用户体验改善。

「工具解锁」页面支持中文搜索、等级与解锁筛选，展示基础权限和当前状态下的决定及原因。成功和失败反馈分别设每日额度，照料不发任务经验；升级门槛、在线衰减与可复现的闭环实验见 [状态机制说明](docs/emotion-system.md)。

网页联网聊天使用本地控制台的 [`/demo/`](http://127.0.0.1:8766/demo/)，复用桌面进程的 LangChain 服务。在线演示保留独立离线模拟，并提供跳转到本地入口；浏览器不保存模型密钥，危险操作在桌面确认。

在聊天中输入 `/project 帮我做一个 Python 命令行待办工具，支持新增、列表和完成，附 README 与自检脚本`，即可明确进入项目编排。默认交付到用户家目录的 `DesktopPetProjects/<任务编号>/`；运行检查仍需桌面确认。普通聊天不增加规划请求，项目各步骤共享状态快照与预算。使用条件和能力边界见[小型项目任务](docs/project-tasks.md)。

## 安装与启动

主要支持 Windows，建议使用 Python 3.10，在项目专用虚拟环境安装依赖。
模型、角色参考音频与 Live2D 素材需要另外准备，不随 Git 仓库分发。

```powershell
git clone https://github.com/255856/Smart-Desktop-Pet.git
cd Smart-Desktop-Pet
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements/runtime.lock
Copy-Item config/examples/config.example.yaml config.yaml
# 编辑 config.yaml，填写 llm.base_url、llm.api_key 和 llm.model 后启动
.\.venv\Scripts\python.exe main.py
```

后续命令中的 `python` 均指项目虚拟环境的解释器，可先执行
`.\.venv\Scripts\Activate.ps1`，或继续使用上面的完整解释器路径。
双击启动入口优先使用 `.venv`；再次启动会唤醒现有桌宠。

启动时会自动启动或复用**记忆服务**（`127.0.0.1:8788`）和
**控制台**（`http://127.0.0.1:8766`）。Agent 统一使用 LangChain；
首次启动没有历史数据时，会创建本机存档和数据库。

按需要补充能力：

- **开发测试与语义记忆**：安装 `requirements/dev.lock`；语义模型需显式准备，见 [依赖说明](requirements/README.md) 和 [记忆服务](docs/memory-sidecar.md)。缺少语义模型时记忆检索会降级。
- **语音输入**：安装 `requirements/voice.lock`，并准备 ASR 模型。
- **Live2D**：运行依赖已包含 WebEngine；另准备模型素材。模型或渲染不可用时保留托盘、聊天和设置入口，提示选择有效模型，见 [Live2D 接入](docs/live2d-integration.md)。
- **语音输出与翻唱**：按 [语音接入](docs/tts-integration.md) 配置引擎；GPT-SoVITS、RVC 使用各自的安装环境。
- **联网搜索**：填写 `brain.tavily_api_key`；留空时尝试 DuckDuckGo。
- **活动感知与邮件**：分别配置 [ActivityWatch](docs/activitywatch-integration.md) 和控制台的 [邮箱连接](docs/mail.md)。

## 配置

`config.yaml`（照着 `config/examples/config.example.yaml` 改）常用几项：

| 键 | 说明 |
|---|---|
| `llm.api_key` / `llm.model` | 模型与 key |
| `character.character_file` | 人设：`characters/xiaoxi.yaml`（小汐）/ `xiaoxiao.yaml`（小晓）/ `dfy.yaml`（大肥鱼） |
| `brain.tavily_api_key` | 联网搜索用 Tavily |
| `window.scale` | 桌宠大小 |
| `brain.langchain.*` | 模型、工具、执行时间和子任务预算上限 |
| `llm.stream` | 是否启用模型流式输出 |

完整字段见 [配置参考](docs/config-reference.md)。`config.yaml`、`settings.json`、
`mcp_servers.yaml` 和 `.env` 属于本机配置，可能包含凭据，已由 Git 忽略。

## 模型、素材与技能

下表是本机放置位置。模型权重、参考音频和版权素材不进 Git，
资源来源及准备方法见 [资源说明](docs/资源下载说明.md)。

| 东西 | 位置 | 说明 |
|---|---|---|
| RVC 权重 / 索引 | `models/rvc/weights/`、`models/rvc/indices/` | 按所用音色准备 |
| RVC F0 / 编码器 | `models/rvc/rmvpe/`、`hubert_base/`、`pretrained_v2/` | 音高提取与内容编码 |
| 人声分离模型 | `models/rvc/pymss_weights/` | 翻唱前分离人声 |
| RVC 脚本 | `scripts/rvc/rvc_sing.py`、`rvc_fetch.py` | 唱歌 / 下载+分离 |
| TTS 权重 | `GPT-SoVITS-*/` | GPT-SoVITS 本体与音色权重 |
| 参考音频 | `voice/<角色>/` | 各角色的参考音色 |
| 技能 | `skills/*.md` | 行为覆盖包，模型用 `use_skill` 自己取 |

GPT-SoVITS 默认从项目下的 `GPT-SoVITS-v2pro-20250604-nvidia50/` 启动，
也可以先启动一套外部 TTS 服务，再通过 `character.gptsovits_url` 接入。
目录副本占硬盘；运行服务、加载模型才占内存和显存。避免重复启动相同用途的服务。
RVC 的代码和虚拟环境放在独立安装目录，通过养成语音配置连接。

## 数据与初始化

聊天、记忆、养成存档、邮件缓存、提醒和追踪记录保存在本机 `data/`，
附件及生成素材放在 `assets/uploads/` 等运行目录。这些数据均不上传 GitHub。

```powershell
# 只预览，不删除
python scripts/data/reset_project_data.py
# 退出桌宠并停止后台服务后，实际清空运行数据
python scripts/data/reset_project_data.py --apply
# 从初始状态启动
python main.py
```

`--apply` 会删除历史数据、旧备份、记忆索引、附件、上传头像和生成音频，
保留 API 配置、角色与模型。需要的文件请先备份到 `data/` 之外。
旧家目录存档、自定义数据路径及完整范围见 [数据初始化说明](docs/data-reset.md)。

## 目录结构

```text
app/
  agents/            Agent、模型接口、提示词与工具
  modules/           按功能划分：pet / chat / mail / voice / games / console …
    console/static/  控制台前端，与 FastAPI 后端一起维护
  infra/             Live2D 渲染、MCP 等外部适配
  core/              公共配置、日志、平台设施
  ui/                Qt 窗口和控件
  main.py            桌面应用装配与启动
memory_sidecar/      独立记忆服务
characters/         人设与风格约束
assets/ models/ voice/  本机素材与模型
requirements/       运行和开发依赖
scripts/            启动、自检、评测与数据维护脚本
tests/              按功能组织的测试及 browser/ 离线 DOM 检查
docs/               项目使用、集成、架构与维护文档
data/ logs/         本机运行数据与日志（不入库）
```

详细职责、依赖方向和旧目录映射见 [架构说明](docs/architecture.md)。

## 常用命令

先安装开发依赖；JS 测试需要 Node.js，并执行 `npm --prefix tests/browser ci`。
测试按功能分组，参数化用例数和测试文件数是两个口径，见 [测试导航](tests/README.md)。

```powershell
python -m pip install -r requirements/dev.lock
python -m pytest tests/ -q                # 默认不调用真实模型；慢测试加 --run-slow
python -m ruff check app memory_sidecar scripts tests
python scripts/verify_features.py --no-gui # 离线功能自检
python scripts/check_tool_docs.py         # 工具清单与文档对账
python scripts/measure_turn_latency.py    # 真 API 端到端计时
python scripts/eval_memory_recall.py      # 记忆召回评测
```

## 文档

| | |
|---|---|
| **完整项目文档** | [docs/project-overview.md](docs/project-overview.md) ← 总纲，介绍项目用这份 |
| 快速上手 | [docs/quickstart.md](docs/quickstart.md) |
| 架构总览 | [docs/architecture.md](docs/architecture.md) |
| 工具清单 | [docs/tools-reference.md](docs/tools-reference.md) |
| 长期记忆 | [docs/memory-sidecar.md](docs/memory-sidecar.md) |
| 配置字段 | [docs/config-reference.md](docs/config-reference.md) |
| Live2D 接入 | [docs/live2d-integration.md](docs/live2d-integration.md) |
| 桌面交流、语音唤醒和隐私 | [docs/desktop-conversation.md](docs/desktop-conversation.md) |
| 语音接入 | [docs/tts-integration.md](docs/tts-integration.md) |
| 活动感知 | [docs/activitywatch-integration.md](docs/activitywatch-integration.md) |
| 排错 | [docs/troubleshooting.md](docs/troubleshooting.md) |
| 开发与测试 | [docs/dev-testing.md](docs/dev-testing.md) |
| 维护与评测脚本 | [scripts/README.md](scripts/README.md) |
| 数据初始化 | [docs/data-reset.md](docs/data-reset.md) |

计划、审查和验收记录统一保存在本地 `docs/Develop/`，不提交到 GitHub。

## 已知限制

- **联网搜索**要 Tavily key 才稳（免 key 的 DuckDuckGo 在部分网络下连不通）；
- **本地 GPT-SoVITS 语音**依赖独立模型服务（默认 :9880）；也可使用 Edge、小米 MiMo、MiniMax 或 OpenAI 兼容语音 API；
- **Live2D** 需要 `PyQtWebEngine` 与有效模型；加载失败时进入恢复模式，可从设置重新选择。

## 许可

[MIT](LICENSE)
