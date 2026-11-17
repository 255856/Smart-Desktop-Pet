# 桌面宠物 · Smart Desktop Pet — 完整项目文档

> 版本：2026-11-07 · 对应代码：`master` @ `96538ca`
> 一句话定位：**一个住在桌面上的 AI 伙伴 —— 会记住你、主动搭话、调用工具、跟你下棋。**

本文件是项目的**总纲**：一站式讲清「它是什么、怎么做的、每个能力怎么用、怎么跑起来、有什么边界」。
想深入某个子系统时，右下角链接指向 `docs/` 下的专题文档。

---

## 目录

1. [项目定位与核心卖点](#一项目定位与核心卖点)
2. [能力全景](#二能力全景)
3. [系统架构](#三系统架构)
4. [功能详解](#四功能详解)
5. [技术栈](#五技术栈)
6. [快速开始](#六快速开始)
7. [配置详解](#七配置详解)
8. [目录结构](#八目录结构)
9. [对外介绍话术](#九对外介绍话术)
10. [开发与测试](#十开发与测试)
11. [安全设计](#十一安全设计)
12. [已知限制与边界](#十二已知限制与边界)
13. [专题文档索引](#十三专题文档索引)

---

## 一、项目定位与核心卖点

### 1.1 它是什么

**Smart Desktop Pet** 是一个常驻 Windows 桌面的桌面宠物程序。它不是单纯的挂件动画，而是一个具备
**感知 → 记忆 → 决策 → 表达**完整闭环的本地 AI 智能体：

- **感知**：读系统状态（电量、进程、剪贴板）、读文件、读活动感知（你正在用哪个软件）、读邮件
- **记忆**：独立的长期记忆服务，向量 + 词法双路检索，跨会话记住关于你和它自己的事
- **决策**：ReAct / LangChain 双后端自主规划、调用 77 个工具，并受状态与风险规则约束
- **表达**：逐句上屏 + 情感化语音朗读 + 表情动画 + 主动冒泡搭话

### 1.2 五个核心差异化

| 卖点 | 含义 | 与常见桌宠的区别 |
|------|------|------------------|
| **真·长期记忆** | 独立 sidecar 服务，8 类记忆卡 + 3 大分区，向量/BM25/重排三段式召回 | 普通桌宠只有一句 if 判断 |
| **状态影响决策** | 心情/饱食/好感/等级量化为 LOW/MID/HIGH，40 条规则表决定工具放行、弹窗、拒绝或拒绝任务 | 状态只是装饰数值，不参与决策 |
| **真·主动行为** | 空闲 25–45 分钟主动开口，7 类理由轮换选题，会避开你正在开会 | 只能被动问答 |
| **可执行工具** | 67 个内置工具 + 10 个 MCP 工具，能开应用、设提醒、查文件、读邮件、生成图像 | 只会输出文本 |
| **双渲染后端** | sprite 帧动画零依赖开箱即用，Live2D 走 Cubism SDK 带表情/动作/待机 | 只支持一种动画 |

---

## 二、能力全景

| 维度 | 能力 |
|------|------|
| **对话** | 双后端（自研 ReAct / LangChain）、流式逐句上屏、10 种情绪标注、语音条、表情包、附件、多会话 |
| **记忆** | 8 类记忆卡、3 分区（身份/价值观/程序性）、向量+BM25+重排、遗忘曲线、睡后整理、可视化编辑 |
| **主动** | 定时冒泡、7 类选题理由、AFK 感知、会议自动静音、14 天行为规律画像 |
| **工具** | 77 个（67 内置 + 10 MCP），覆盖系统、文件、时间、搜索、记忆、生成、桌宠自身 |
| **养成** | 饱食 / 心情 / 好感 / 等级(1–10) / 经验，状态闭环影响回答语气与工具权限 |
| **语音** | ASR 语音输入、Edge / MiniMax（可克隆）/ GPT-SoVITS 三套 TTS、RVC 翻唱唱歌 |
| **游戏** | 五子棋（中国象棋、狼人杀）三个完整可玩小游戏 |
| **渲染** | Live2D（Cubism 4 Web SDK）/ sprite 帧动画双后端自动降级 |
| **集成** | ActivityWatch 活动感知、邮件收发（IMAP/SMTP）、Windows 计划任务闹钟、MCP 协议扩展 |
| **控制台** | 本地 FastAPI Web 控制台：设置、记忆管理、账本、诊断、收件箱、语音任务 |

---

## 三、系统架构

### 3.1 分层视图

```
┌────────────────────────────────────────────────────────────────────┐
│  UI 层    app/ui/       桌宠窗 · 聊天窗 · 记忆面板 · 游戏窗 · 闹钟窗   │
│                     （UIController 统一总控）                       │
├────────────────────────────────────────────────────────────────────┤
│  渲染层   app/infra/rendering/  Live2DRenderer · SpriteRenderer · Factory │
├────────────────────────────────────────────────────────────────────┤
│  大脑层   app/agents/    Agent · LLMClient · 记忆 · 主动 · 陪伴策略     │
│                     · LangChain · 提示词层 · 防幻觉 · 会话 · 技能     │
├────────────────────────────────────────────────────────────────────┤
│  语音层   app/modules/voice/    ASR(faster-whisper) · TTS(edge/minimax/gptso)│
│                     · 音色管理 · 任务取消                             │
├────────────────────────────────────────────────────────────────────┤
│  引擎层   app/modules/pet/   PetState · ToolRegistry(77) · 提醒 · 贴纸      │
│                     · 聊天记录 · 小游戏                                │
├────────────────────────────────────────────────────────────────────┤
│  核心层   app/core/     配置 · 设置持久化 · 托盘 · 单实例 · 邮件       │
│                     · 闹钟 · 通知 · 路径 · 异常恢复                    │
├────────────────────────────────────────────────────────────────────┤
│  MCP 层   app/infra/mcp/      activitywatch_server · filesystem_server      │
│                     · voice_server（stdio JSON-RPC 子进程）          │
├────────────────────────────────────────────────────────────────────┤
│  外部服务   记忆 sidecar(:8788) · 控制台(:8766) · GPT-SoVITS(:9880)  │
│           ActivityWatch(:5600) · MCP Server（可外挂任意实现）        │
└────────────────────────────────────────────────────────────────────┘
```

**设计原则**：大脑层不认识 Qt，引擎层不认识 LLM。所有跨层通信走显式依赖注入（`build_default_tools(state=..., reminders=..., memory=...)` 这类显式入参），因此单层可独立测试。

### 3.2 启动时序

```mermaid
sequenceDiagram
    participant U as 用户
    participant M as main.py
    participant A as app/main.py
    participant P as PetWindow
    participant B as BrainController
    participant T as TTS
    participant L as LLM

    U->>M: python main.py
    M->>M: 注入 .local-packages / 探测关键 C 扩展
    M->>A: from app.main import main()
    A->>A: 加载 config.yaml
    A->>A: 启动诊断卡（可聊天/可朗读/记忆可用）
    A->>A: 拉起记忆 sidecar(:8788) + 控制台(:8766)
    A->>T: 需要时拉起 GPT-SoVITS 子进程(:9880)
    A->>P: create_renderer（sprite / live2d，失败自动回落）
    A->>B: BrainController(root, cfg, state, reminders)
    A->>U: 桌宠窗口 + 托盘图标
    U->>P: 双击 / 说话
    P->>B: 发送消息
    B->>L: chat_stream(messages)
    L-->>B: text_delta / tool_call / done
    B->>T: 合成朗读 + 口型同步
    B-->>P: 流式回流（气泡 + 表情）
```

**关键点**：Live2D 的 `QWebEngineView` 延迟到事件循环首帧之后才创建（早期版本 6 次 access violation 都停在 `_ConsolePage` 构造）；渲染器工厂失败时**静默回落 sprite 且永不向上抛异常**。

### 3.3 一次对话的完整链路

```mermaid
flowchart TD
    A[用户输入] --> B[意图检测 force_tool_use]
    B -->|需工具| C[tool_choice=required]
    B -->|纯聊天| D[stream chat]
    C --> E[模型产出 tool_call]
    E --> F[风险闸门<br/>lookup_decision]
    F -->|SAFE| G[直接执行]
    F -->|CONFIRM| H[弹窗等主人确认]
    F -->|REJECT| I[返回拒绝 ToolMessage]
    G --> J[工具结果回模型]
    H --> J
    I --> J
    J --> K[Reflector 评估]
    K -->|ok| L[输出 final]
    K -->|幻觉| M[force_retry 注入强提示]
    M --> E
    D --> L
    L --> N[状态回写<br/>mood/sat/favor/exp]
    N --> O[逐句上屏 + TTS 朗读 + 表情]
```

### 3.4 服务端口

| 端口 | 服务 | 说明 |
|------|------|------|
| 8766 | 控制台（FastAPI） | 设置、记忆、账本、诊断、收件箱 |
| 8788 | 记忆 sidecar | 独立进程，长期记忆的读写与检索 |
| 9880 | GPT-SoVITS | 本地 TTS / 歌声合成（可选） |
| 5600 | ActivityWatch | 活动感知数据源（需自行安装） |
| 8765 | Live2D 静态 Demo | 纯展示用的模型浏览器 |

---

## 四、功能详解

### 4.1 对话与智能体

#### 双后端设计

| | `lightweight`（默认） | `standard` |
|---|---|---|
| 实现 | 手写 ReAct：Planner → Executor → Reflector | LangChain 1.0+ `create_agent` + LangGraph |
| 依赖 | 零额外依赖 | 需装 langchain / langgraph 等 |
| 特点 | 启动快、可控、便于自定义中间件 | 生态成熟、自动持久化 checkpoint |

#### LangChain 后端的 6 个中间件

| 中间件 | 作用 |
|--------|------|
| `orphan_tool_pruner` | 清理没有对应 tool_call 的孤儿 ToolMessage |
| `grounding` | 动态注入防幻觉提示与确认协议 |
| `risky_tool_logger` | 高危工具调用落审计日志 |
| `RiskyToolConfirm` | 命中人工确认策略时弹窗（HITL） |
| `PostLLMStateGuard` | 状态不允许时，把模型响应改写为拒绝 |
| `ToolPhaseBudget` | 工具阶段 120 秒时间预算，超时收敛 |

#### 三层抗幻觉

1. **意图驱动** `force_tool_use`：检测到「打开 XX / 提醒 XX / 记住 XX / 查询」类意图，首轮自动带 `tool_choice="required"`
2. **强制重试** `force_retry`：模型只回文字不调工具时，注入强提示重试一次
3. **强制 final 阶段**：连续多轮纯调工具无文字时，去掉 tools 强制模型给出结论

#### 上下文与成本控制

- `compaction.py`：摘要并遗忘式压缩长对话
- `token_ledger.py`：每次模型调用落 JSONL 账本（`data/token-usage.jsonl`），含 token 三桶（prompt / completion / cache hit-write-miss）与成本
- `model_prices.py`：两张价目表（USD 面板契约 + CNY 真实计费），含阶梯计价与高峰倍率
- `reasoning_content` 剥离：DeepSeek-r1 的 `<think>`、跨 delta 的英文 CoT 都会被剥离后再上屏

### 4.2 长期记忆系统

#### 架构

```
app/agents/memory/memory_client.py          ← 大脑侧客户端
        │ HTTP
        ▼
memory_sidecar/server.py  (:8788)   ← 独立进程，标准库 http.server
        │
        ├── store.py                 Chroma 向量库 + SQLite 元数据
        └── 删除记忆进入 deleted/，支持恢复
```

#### 端点（14 个）

| 方法 | 端点 | 用途 |
|------|------|------|
| GET | `/health` `/healthz` `/list` `/stats` `/graph` `/sleep/plan` `/` | 健康、列举、统计、关系图、睡后整理计划 |
| POST | `/search` `/upsert` `/delete` `/restore-deleted` `/supersede` `/rebuild` `/sleep/apply` | 检索、写入、删除、恢复、覆盖、重建索引、执行睡后整理 |

#### 检索管线（三段式）

```
Chroma 向量召回  ─┐
                  ├─► RRF 融合 (k=60) ─► cross-encoder 重排
BM25s + jieba ───┘                              │
                                                 ▼
                          rel = tanh(logit/2)
                          最终分 = rel × (0.4 + 0.6×衰减) × 心情权重(1.15) × 重要度(0.5+0.5×imp)
```

- 衰减：`0.5 ** (age_days / half_life)`，各类型半衰期 2 → 3650 天
- 三道相关性闸门：score-ratio ≥ 0.12、cosine ≥ 0.42、dense-keep ≥ 0.75
- Embedding：`BAAI/bge-small-zh-v1.5`；重排：`bge-reranker-v2-m3`（GPU）/ `bge-reranker-base`（CPU），预算 0.8 秒

#### 分区与记忆卡

| 分区 | 内容 | 加载方式 |
|------|------|----------|
| `identity` | 自我认知：我是谁、我的设定 | 常驻 system prompt |
| `value` | 价值观：我的原则与偏好 | 常驻 + 情绪权重 |
| `procedural` | 程序性：行为习惯与做事套路 | 按需加载 |

记忆卡 8 种：`thought` / `topic` / `event` / `fact` / `impression` / `procedural` / `identity` / `value`。

### 4.3 主动行为（主动搭话）

`ProactiveBrain` 在空闲时主动开口：

- **间隔**：随机 25–45 分钟（下限可配到 2 分钟）
- **7 类选题理由**：`memory`（想起你的事）/ `context`（接着刚才的话题）/ `aw`（你在忙什么）/ `idea`（它自己的想法）/ `state`（自己的状态）/ `routine`（你的作息规律）/ `time`（时间点）
- **20 条 idea 种子**，用户可自行扩展
- **克制的智能**：AFK 感知（你不在就不打扰）、会议自动静音 30 分钟、OCR 限流 300 秒
- **规律画像**：从 ActivityWatch 聚合 14 天的时段-活动直方图

### 4.4 养成系统与决策耦合（核心创新）

这是本项目最有特色的设计：**桌宠的状态不是装饰数字，而是真的参与工具调用的准入决策**。

```mermaid
flowchart LR
    A[PetState<br/>饱食/心情/好感/等级] -->|quantize + hysteresis| B[LOW / MID / HIGH]
    B --> C[lookup_decision<br/>40 条规则表]
    C -->|ALLOW| D[工具直接执行]
    C -->|CONFIRM| E[弹窗等主人确认]
    C -->|REJECT| F[拒绝该工具]
    C -->|REFUSE| G[任务级拒绝]
    D --> H[apply_outcome]
    E --> H
    F --> H
    G --> H
    H -->|Δmood/Δsat/Δfavor/Δexp| A
    C -.->|JSON-line 审计| I[data/companion_log.txt]
```

- **量化**：四轴（饱食/心情/等级/好感）离散为 LOW/MID/HIGH，带 hysteresis 防抖（LOW→MID 需涨到 40，HIGH→MID 需跌到 60）
- **规则表**：`RULES_TABLE` 实际 40 条（11 + 20 + 9），分布 ALLOW 19 / CONFIRM 14 / REJECT 4 / REFUSE 3
- **工具风险五档**：SAFE / LOW / MEDIUM / HIGH / IRREVERSIBLE
- **数值参数化**：`app/core/configuration/companion_config.yaml` 承载全部范围、量化阈值、升级公式（`100 × level^1.5`）、时间衰减与事件钩子，代码里不 hardcode
- **闭环**：任务成功/失败、主人采纳/拒绝、喂食互动都会回写状态，形成正反馈

### 4.5 工具系统（77 个）

模型通过 OpenAI 兼容的 Function Calling 协议调用工具。

| 类别 | 数量 | 代表工具 |
|------|------|----------|
| 信息查询 | 4 | `get_current_time` `get_pet_status` `system_info` `get_weather` |
| 时间与提醒 | 6 | `add_reminder` `list_reminders` `delete_reminder` `countdown` `list_countdowns` `cancel_countdown` |
| 搜索/记忆/黑话 | 7 | `web_search` `remember_fact` `recall_memory` `forget_memory` `query_slang` `submit_slang` `update_self` |
| 计算与转换 | 3 | `calculate` `convert_units` `date_info` |
| 应用与文件 | 15 | `open_app` `open_website` `read_file` `edit_file` `multi_edit` `search_files` `grep_files` `glob_files` `list_installed_apps` … |
| 桌宠自身 | 6 | `feed_self` `play_animation` `change_pet_emotion` `say_to_user` `send_sticker` `use_skill` |
| 系统控制 | 20 | `get_battery` `lock_screen` `list_processes` `kill_process` `set_wifi` `set_bluetooth` `get_volume` `take_screenshot_tool` `send_notification` … |
| MCP 外部工具 | 10 | `mcp_aw_*`（4）`mcp_fs_*`（3）`mcp_voice_*`（3） |
| 生成 / 委派 | 4 | `generate_image` `generate_video` `generate_audio` `Task`（子智能体） |

**亮点设计**：

- **子智能体 `Task`**：把复杂任务派给独立上下文的下级 agent，主 agent 不被中间结果撑爆
- **技能包 `use_skill`**：16 个 Markdown 行为包（`code-review` `systematic-debugging` `test-driven-development` `writing-plans` `poem` `research` …），模型自己按需读取
- **文件工具共用同一套白名单**（家目录 + 项目根 + 追加根），相对路径按 cwd 解析，不会跨项目乱猜
- **搜索有预算**：统一的有界目录遍历器，跳过缓存/依赖/权重目录，预算耗尽时如实显示"已搜索范围"和"尚未搜索完"

### 4.6 MCP 扩展

通过 `mcp_servers.yaml` 挂载任意 MCP 兼容服务，工具以 `mcp_<server>_<tool>` 并入工具体系。

内置三个 server：

| Server | 工具 |
|--------|------|
| `activitywatch_server` | `aw_status` `aw_get_current_window` `aw_get_recent_activities` `aw_get_browser_tabs` |
| `filesystem_server` | `fs_read_file` `fs_list_dir` `fs_search_files`（受沙箱白名单限制） |
| `voice_server` | `speak` `sing`（+ `collect_samples` `clone_voice`） |

启动方式：`python -m app.infra.mcp.<server>` 作为 stdio JSON-RPC 子进程，`bridge_to(registry)` 把每个 MCP 工具包装成同步工具。子进程随桌宠进程树用 Job Object 一起回收。

### 4.7 语音

| 环节 | 实现 |
|------|------|
| **ASR 语音输入** | faster-whisper 本地模型（base / zh），长按说话；默认关闭（启动慢、占 ~300MB） |
| **TTS · Edge** | 微软 Edge 朗读服务，零配置，默认音色 `zh-CN-XiaoxiaoNeural` |
| **TTS · MiniMax** | 云端 TTS + **声音克隆**（上传样本 → 自动克隆 → 得到专属 voice_id） |
| **TTS · GPT-SoVITS** | 本机 :9880，可挂自定义音色权重（角色参考音频在 `voice/<角色>/`） |
| **唱歌** | RVC 声线转换 + 人声分离（`models/rvc/pymss_weights/`），支持翻唱 |
| **情感韵律** | 10 种情绪（happy/sad/angry/surprised/scared/confused/shy/proud/thinking/talking）映射到韵律参数 |
| **音频处理** | ffmpeg 混音 + 响度归一化（目标 RMS 0.30）、带过期的合成缓存 |
| **任务控制** | 排队/下载/分离/转换/失败全状态可见，可取消、可重试；取消会真正终止对应子进程 |

### 4.8 渲染与动画

| 后端 | 依赖 | 特性 |
|------|------|------|
| **sprite** | 无 | PNG 帧动画，帧时长可调，支持淡入淡出切换 |
| **Live2D** | `PyQtWebEngine`（~250MB） | Cubism 4 Web SDK + PIXI，表情/动作/待机/呼吸/视线跟随/随机表情 |

Live2D 子图：

```mermaid
graph LR
    subgraph Win["PetWindow (QWebEngineView)"]
        HTML[live2d_bridge.html]
        PIXI[pixi-live2d-display]
        CUBISM[cubism-sdk]
    end
    subgraph Py["Live2DRenderer (Python)"]
        HTTP[ThreadingHTTPServer<br/>随机端口]
        MODEL[model3.json 动态注入]
        BRIDGE[QWebChannel]
    end
    PIXI --> CUBISM
    HTML --> PIXI
    HTML -- "messageReceived" --> HTTP
    HTTP -- "set_expression / play_motion / focus(x,y)" --> MODEL
    BRIDGE -- "motion_finished" --> MODEL
```

内置 `ThreadingHTTPServer`（随机端口）绕过 Chromium CORS，让 PIXI 直接 `fetch('model3.json')`；回传时动态注入 Motions（idle / Zzz）与 Expressions 段，**原始模型文件不动**。

每个模型可用 `*.model.yaml`（`assets/live2d_profiles/`）声明五段能力：emotions / actions / sleep / watermark / random_expression。

### 4.9 界面

| 界面 | 文件 | 说明 |
|------|------|------|
| 桌宠窗 | `pet_window.py` `pet_panel.py` | 无边框、可拖拽、置顶、可调透明度；点按有反馈动画 |
| 聊天窗 | `chat_window/`（13 个模块） | 流式气泡、工具调用卡片、附件、命令补全、历史、头像切换 |
| 记忆面板 | `memory_panel.py` | 查看/编辑/删除长期记忆，删除前存恢复副本 |
| 控制台 | `app/modules/console/dashboard.py` | 本地 Web 控制台 |
| 闹钟窗 | `alarm_window.py` | 到点提醒弹窗 |
| 游戏窗 | `gomoku_window.py` `xiangqi_window.py` `werewolf_window.py` | 三个小游戏 |
| 托盘 | `core/tray.py` | 显示/隐藏、聊天、收件箱、控制台、Live2D Demo、诊断、记忆管理、退出 |
| Live2D 设置 | `live2d_scene_dialog.py` | 模型与场景配置 |

### 4.10 小游戏

| 游戏 | 玩法 | 对手 |
|------|------|------|
| **五子棋** | 15×15，禁手规则 | AI（3 档难度 easy/normal/hard：必杀必堵 + 棋型评分，简单档会故意漏堵约 30%） |
| **中国象棋** | 完整规则，走法与判定由 cchess 生成 | AI（自研评估函数 + alpha-beta 搜索，三档难度 = 搜索深度 1/3/4，深度 3≈1s、深度 4≈14s，搜索放子线程） |
| **狼人杀** | 9 座：1 真人 + 8 NPC，含夜晚结算、投票计票、遗言、竞选、PK 发言 | 桌宠担任**主持人/上帝**（不占座） |

### 4.11 邮件、提醒与闹钟

| 能力 | 实现 |
|------|------|
| **邮件收发** | IMAP 收 / SMTP 发，HTML 正文解析、附件、列表、读信、回复；凭据用 **Windows DPAPI** 加密存储 |
| **提醒** | SQLite 存储 + JSON 迁移，支持「明天下午三点提醒我…」这类中文快捷解析 |
| **系统闹钟** | Windows 计划任务（schtasks）真正注册系统级闹钟；装不上时如实降级为"只在本进程内提醒" |
| **通知** | 系统通知 + 桌宠气泡 + 语音播报 |

### 4.12 活动感知（ActivityWatch）

```mermaid
sequenceDiagram
    participant U as 用户
    participant P as 桌宠
    participant M as mcp_aw_* 工具
    participant S as aw_server (:5600)

    U->>P: 过去 5 分钟在做什么？
    P->>M: mcp_aw_get_recent_activities
    M->>S: GET /api/0/buckets
    S-->>M: buckets
    M->>S: GET /api/0/.../events
    S-->>M: window 事件
    M-->>P: 字符串结果
    P-->>U: 主人过去 5 分钟在 VSCode
```

三种错误信息分别对应"服务没跑 / 没装 watcher / watcher 没在记"，让模型能直接告诉用户怎么修。

### 4.13 本地控制台

FastAPI 应用，`/` 为页面，覆盖四类 API：

- **统计与运行**：`/api/stats` `/api/runs` `/api/runs/{rid}` `/api/overview`
- **陪伴与记忆**：`/api/companion` `/api/memory` `/api/memory/graph` `/api/memory/partitions` `/api/memory/sleep`
- **配置与工具**：`/api/settings` `/api/config` `/api/tools` `/api/reconciliation` `/api/state` `/api/voice` `/api/avatar` `/api/diagnostics` `/api/health`
- **运维**：`/api/maintenance/{status,backup,reset-ledger,reconciliation,rebuild-vector-index}`

另有收件箱（`/api/inbox`）、语音任务（`/api/voice/jobs`）、账本（`ledger_routes.py`）与导航路由。

---

## 五、技术栈

| 层 | 选型 |
|----|------|
| 语言 | Python 3.10 / 3.11 / 3.12（CI 三版本矩阵） |
| GUI | PyQt5 + PyQtWebEngine（Live2D 渲染） |
| Web 服务 | FastAPI + Uvicorn（控制台） |
| HTTP 客户端 | httpx（异步，统一 OpenAI 兼容协议） |
| 存储 | SQLite（会话/提醒/账本/记忆元数据）+ Chroma（向量库） |
| 检索 | Chroma + bm25s + jieba + cross-encoder（BGE 系列） |
| 语音 | faster-whisper（ASR）、Edge / MiniMax / GPT-SoVITS（TTS）、RVC（翻唱） |
| Agent | 自研 ReAct；可选 LangChain 1.0+ / LangGraph |
| 扩展 | MCP（Model Context Protocol）stdio JSON-RPC |
| 测试 | pytest（1000+ 用例）、Ruff 静态检查、CI GitHub Actions |

**LLM 供应商无关**：`llm_client.py` 统一走 `POST {base_url}/chat/completions`，OpenAI / DeepSeek / Anthropic / Gemini / Ollama / MiniMax 的差异由配置项 + usage 字段别名归一处理，没有分家的厂商类。

---

## 六、快速开始

### 6.1 环境要求

- Python 3.10+
- Windows 10/11（系统闹钟、DPAPI、计划任务依赖 Windows 特性）
- 可选：`PyQtWebEngine`（Live2D）、`sounddevice` + `faster-whisper`（语音输入）

### 6.2 安装与启动

```bash
git clone <repo> && cd desktop-pet
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
cp config/examples/config.example.yaml config.yaml     # Windows: copy config/examples/config.example.yaml config.yaml
# 编辑 config.yaml 填入 llm.api_key
python main.py
```

Windows 用户也可以直接双击 `start.bat`（会优先使用 `.venv`；再次启动会唤醒已有窗口而不是开第二个实例）。

### 6.3 启动后会自动拉起

| 组件 | 端口 | 是否必需 |
|------|------|----------|
| 记忆 sidecar | 8788 | 必需（记忆功能） |
| 控制台 | 8766 | 可用 `--no-dashboard` 关掉 |
| GPT-SoVITS | 9880 | 可选（未启动则只出文字） |

### 6.4 首次启动诊断卡

控制台首次加载会显示一张状态卡，分别展示**可聊天 / 可朗读 / 可唱歌 / 记忆可用**四格的真实状态，并给出具体降级原因和对应的设置入口——不会让用户对着"桌宠没反应"猜原因。

---

## 七、配置详解

配置分两处：`config.yaml`（启动期配置，改动需重启）与 `settings.json`（运行时设置，控制台可改，多数即时生效）。

### 7.1 `config.yaml` 常用键

| 键 | 说明 |
|----|------|
| `llm.base_url` / `llm.api_key` / `llm.model` | 模型服务与凭据 |
| `llm.stream` / `llm.temperature` / `llm.max_tokens` | 生成参数 |
| `character.character_file` | 人设：`characters/xiaoxi.yaml`（小汐）/ `xiaoxiao.yaml`（小晓）/ `dfy.yaml`（大肥鱼） |
| `character.persona` | 直接内联的人格描述（system prompt） |
| `character.tts_engine` | `edge` / `minimax` / `gptsovits` |
| `window.scale` / `always_on_top` / `show_in_taskbar` | 桌宠窗口行为 |
| `pet.renderer` | `sprite`（默认）或 `live2d`；`live2d` 不可用时自动回落 sprite |
| `brain.backend` | `lightweight`（自研 ReAct，默认）/ `standard`（LangChain） |
| `brain.tools_enabled` | 是否允许模型调用工具 |
| `brain.proactive_enabled` / `proactive_min_minutes` / `proactive_max_minutes` | 主动搭话开关与间隔 |
| `brain.tavily_api_key` | 联网搜索用 Tavily；留空降级 DuckDuckGo |
| `brain.agent.max_turns` / `max_replans` / `reflector_mode` | ReAct 参数 |
| `asr.enabled` / `model_size` / `language` | 语音输入 |
| `mcp.enabled` / `servers_file` / `call_timeout` | MCP 外挂工具 |
| `reminder.enabled` / `data_file` | 提醒存储 |

完整字段见 [config-reference.md](config-reference.md)。

### 7.2 `settings.json` 运行时设置

带 `SETTING_SCHEMA` 声明式定义，分组为：视觉 / 行为 / 语音 / 模型 / 界面。写入采用**原子写**（临时文件 + fsync + `os.replace`），并保留 `.bak.json` 备份。

支持的类型：bool / int / float / str / secret / enum / 带上下界的数值。枚举项只认 `options` 清单里的值，非法值直接拒绝而不是静默接受。

### 7.3 数值与实验配置

| 文件 | 用途 |
|------|------|
| `app/core/configuration/companion_config.yaml` | 养成数值：范围、量化阈值、升级公式、时间衰减、事件钩子、好感规则 |
| `data/companion_config.yaml` | 上者的本地覆盖（不进版本库） |
| `mcp_servers.yaml` | MCP server 清单与暴露策略 |

---

## 八、目录结构

```
desktop-pet/
├── main.py                    启动入口（路径注入 + 版本检查 + 拉起 app.main）
├── config.yaml                运行配置（用户私有）
├── settings.json              运行时设置（控制台可改）
├── app/
│   ├── main.py                真正的应用装配点
│   ├── brain/                 大脑：agent / 提示词 / 记忆 / 主动搭话 / 陪伴策略
│   ├── engine/                引擎：state / tools(77) / reminder / chat_store / stickers
│   ├── ui/                    界面：桌宠 / 聊天窗 / 记忆面板 / 游戏窗 / 闹钟
│   ├── core/                  核心：config / settings / tray / single_instance / mail / alarm
│   ├── animation/             动画：Live2D / sprite / renderer_factory
│   ├── voice/                 语音：ASR / TTS / 音色 / 任务控制
│   ├── mcp/                   MCP 服务：activitywatch / filesystem / voice
│   ├── web/                   控制台：FastAPI 路由 + 前端资源 + 账本
│   ├── games/                 五子棋 / 象棋 / 狼人杀
│   ├── agents/                子智能体
│   └── eval/                  评测用例
├── memory_sidecar/            长期记忆服务（独立进程）
├── characters/                人设 YAML ×3 + style-guide.md（含"AI 味黑名单"）
├── skills/                    行为覆盖包 ×16（Markdown）
├── voice/<角色>/              各角色参考音色音频
├── models/                    RVC 权重 / 索引 / 音高模型 / 人声分离模型（不进版本库）
├── GPT-SoVITS-*/              GPT-SoVITS 本体与音色权重
├── docs/                      全部文档（本文件在此）
├── scripts/                   工具脚本：verify / measure / eval / live2d / rvc
├── tools/                     辅助工具（音色克隆、UI 预览）
├── tests/                     pytest 用例
├── requirements/              分层依赖锁（runtime / dev / voice / memory）
└── assets/                    精灵图与 Live2D 模型
```

---

## 九、对外介绍话术

### 9.1 一句话（电梯版）

> 这是我做的一个**桌面 AI 伙伴**：它常驻在你的桌面角落，会记住你说过的话、空闲时主动找你搭话、能真的帮你打开程序、设提醒、查文件、读邮件，还能陪你下棋和玩狼人杀 —— 而且它的情绪、饱食度、好感度会**真的影响它怎么回应你**，不是装饰数字。

### 9.2 三分钟版（面向评委/面试官）

**它是什么**

一个 Python + PyQt5 写的桌面宠物程序。启动后桌面上有一只可拖拽的宠物，双击打开聊天窗。它接大模型，能力边界不只在聊天——它有一套完整的「感知—记忆—决策—表达」闭环。

**四个我认为值得讲的设计**

1. **状态参与决策（最有特色）**
   桌宠有饱食、心情、好感、等级四个维度，会被量化成 LOW/MID/HIGH，然后查一张 40 条的规则表：低风险工具直接放行，中风险弹窗问你同不同意，高风险直接拒绝。它心情不好的时候，连"打开应用"都可能变成"我不干了"。这是把养成机制做成真正的行为约束，而不是换头像。

2. **长期记忆是真做了检索工程**
   记忆跑在独立进程里（HTTP 服务），8 种记忆卡分 3 个分区。检索是三段式：Chroma 向量召回 + BM25 词法召回 → RRF 融合 → cross-encoder 重排，再叠时间衰减、心情权重、重要度系数，最后过三道相关性闸门。删掉的记忆进 `deleted/` 目录可恢复。

3. **工具是真能执行，不是摆设**
   67 个内置工具 + 10 个 MCP 工具，涵盖开应用、读写文件、设提醒、查天气、截图、OCR、生成图像、翻唱唱歌。文件工具走统一白名单，计算器不用 `eval` 而是用 AST 白名单，危险操作有 40 条规则表把关。

4. **能主动，也能克制**
   空闲 25–45 分钟它会主动开口，7 类选题理由轮换。但它会读 ActivityWatch 知道你是不是在开会，会自动静音 30 分钟——"主动"不等于"打扰"。

**工程上做了什么**

1000+ pytest 用例、CI 三版本矩阵、Ruff 静态检查；配置文件原子写 + 备份；三个本地服务都做了 Host/Origin 校验防止跨站写入；崩溃日志脱敏 + 轮转；子进程用 Job Object 随主进程回收；文件搜索有遍历预算，不会卡死。

### 9.3 功能速查表（用于演示时对照）

| 演示动作 | 会发生什么 |
|----------|-----------|
| 双击桌宠 | 打开聊天窗，问它"几点了"→ 逐句上屏 + 语音朗读 |
| 说"明天上午十点提醒我交周报" | 调用 `add_reminder`，写入 SQLite，提醒弹窗 + 播报 |
| 说"记住我喜欢喝美式" | 调用 `remember_fact` → 写入记忆服务 → 下次会话能召回 |
| 说"我今天在写什么代码" | 调用 `read_file` / `search_files`，命中当前项目而非别的目录 |
| 空闲 30 分钟 | 它主动冒泡，话题来自你的记忆 / 你在做什么 / 它自己的想法 |
| 托盘 → 收件箱 | 读 IMAP 邮件，看正文与附件 |
| 托盘 → 控制台 | Web 控制台：改设置、编辑记忆、看 token 账本、诊断卡 |
| 点小游戏 | 五子棋 / 象棋（人机）、狼人杀（你是 1 号，桌宠当主持人） |
| 装 Live2D 模型 | 切换渲染器，桌宠变成 Live2D 模型，有表情/待机/视线跟随 |

### 9.4 可能被问到的问题

| 问题 | 回答要点 |
|------|----------|
| 为什么用独立进程做记忆？ | 记忆服务要加载 embedding + reranker 模型（数百 MB），跟 UI 进程隔离才能让桌宠启动不卡；也顺带拿到崩溃隔离与独立生命周期 |
| 为什么要写两套 Agent 后端？ | `lightweight` 零依赖、启动快、便于加自定义中间件；`standard` 借 LangChain 生态。用户按需选，不用被框架绑架 |
| 记忆检索为什么要 RRF？ | 向量召回擅长语义、BM25 擅长精确词（如专有名词、文件名），两者结果分布不同，直接加权融合会被一方带偏，RRF（倒数排名融合）更稳 |
| 怎么防止模型"假装做完"了？ | 三层抗幻觉（意图驱动 tool_choice、强制重试、强制 final 阶段）+ 工具执行结果的真实回写 + `honesty` 类测试用例；语音任务失败后不允许在回复里说"搞定了" |
| 本地化程度？ | LLM 走 API（可换 Ollama 本地）；记忆向量库本地（可离线）；TTS 可选本地 GPT-SoVITS；Live2D 完全本地。ASR 本地 faster-whisper |
| 性能？ | 渲染 30fps 上限、隐藏到托盘时完全暂停；嵌入+重排预算 0.8s；象棋搜索深度 4 约 14s 故放子线程 |

---

## 十、开发与测试

### 10.1 常用命令

```bash
python -m pytest -q                      # 默认测试；真实模型用例需 --run-slow
python -m pytest --run-real-models       # 显式开启真实模型验证（占 GPU / 联网）
python scripts/verify_features.py        # 特性自检
python scripts/check_tool_docs.py        # 工具清单与文档对账（防止文档漂移）
python scripts/measure_turn_latency.py   # 真 API 端到端计时
python scripts/eval_memory_recall.py     # 记忆召回评测
ruff check .                             # 静态检查
```

### 10.2 测试策略

| 层次 | 做法 |
|------|------|
| 单元 | 每个工具、每个中间件、每个策略函数独立用例 |
| 契约 | 后端一致性（`test_backend_parity`）、工具 schema 对齐（`test_tool_schema_parity`）、工具名一致性 |
| 安全 | 跨站拦截、文件沙箱、危险工具、计算器边界、MCP 错误状态、`eval` 禁用 |
| 端到端 | 真 MCP server 驱动的点歌链路、真 LangChain E2E、真记忆 sidecar E2E |
| 桌面 | Qt 控件级用例 + 手动验收脚本（`scripts/manual/verify_*.py`） |
| 回归 | 启动耗时、缓存命中率、CoT 预算等性能用例常驻 |

真实模型类用例默认跳过，需显式开启——普通回归不占 GPU、不联网。

### 10.3 代码规范

- Ruff 静态检查：`F401`（未用导入）、`F811`（重复定义）、`F821`（未定义名）、`F822`（`__all__` 不一致）、`B905`（zip 缺 strict）
- 注释策略：只写"为什么"，不写"做了什么"；模块 docstring 说明设计取舍
- 依赖分层：`requirements/runtime.lock`（应用）/ `dev.lock`（开发）/ `voice.lock`（语音）/ 记忆与 Agent 另附清单

---

## 十一、安全设计

| 面 | 措施 |
|----|------|
| **本地服务** | 控制台 / 桌宠控制服务 / 记忆服务统一做 Host 与 Origin 校验，拒绝外部 Host、跨源 Origin 与跨站浏览器请求 |
| **文件访问** | 统一白名单（家目录 + 项目根 + 追加根）+ 相对路径按 cwd 解析 + 20 MiB 通用文档上限 + 读取时即截断 |
| **代码执行** | 计算器用 AST 白名单（不 `eval`），限制表达式长度/节点数/指数/结果范围 |
| **凭据** | 邮件密码用 Windows DPAPI 加密；`settings.json` 的 secret 项在 API 返回中脱敏 |
| **凭据拦截** | `open_app` / `open_website` 属危险工具，默认需人工确认 |
| **进程清理** | 只杀带本项目归属标记且属主已退出的孤儿进程，活跃任务一律保留 |
| **日志** | 崩溃日志脱敏 + 256KB 轮转；决策审计落 JSON-line |
| **恢复** | 配置、文件、记忆的修改前都留恢复副本（`.pet-backups/`、sidecar 的 `deleted/`） |
| **Demo 服务** | Live2D 静态 Demo 默认只允许受信任来源，`--allow-origin` 可追加 |

---

## 十二、已知限制与边界

| 限制 | 现状 | 规避方式 |
|------|------|----------|
| 联网搜索需要 Tavily key | 免 key 的 DuckDuckGo 在部分网络下连不通 | 填 `brain.tavily_api_key` |
| 语音依赖本机 GPT-SoVITS | 未启动 :9880 时只出文字 | 启动 TTS 服务，或改用 Edge / MiniMax |
| Live2D 需要 PyQtWebEngine | 未安装时自动回落 sprite | `pip install PyQtWebEngine` |
| ASR 默认关闭 | 启动慢、占 ~300MB、识别会卡主线程 | 装 `sounddevice` + `faster-whisper` 并开 `asr.enabled` |
| 象棋深度 4 约 14 秒 | 搜索深度与响应速度直接冲突 | 搜索在子线程执行，界面不冻结；默认深度较低 |
| 浏览器工具需受信 Node REPL 服务 | 未配置时明确报错而非假装可用 | 配置受信任的浏览器服务 |
| 多实例 | 已有单实例锁与唤醒通道 | 直接双击 `start.bat` 即可 |

---

## 十三、专题文档索引

| 主题 | 文档 |
|------|------|
| 快速上手 | [quickstart.md](quickstart.md) |
| 顶层架构与时序 | [architecture.md](architecture.md) |
| 工具全集（77） | [tools-reference.md](tools-reference.md) |
| 长期记忆系统 | [memory-sidecar.md](memory-sidecar.md) |
| 配置字段 | [config-reference.md](config-reference.md) |
| Live2D 接入 | [live2d-integration.md](live2d-integration.md) |
| 语音接入 | [tts-integration.md](tts-integration.md) |
| 活动感知 | [activitywatch-integration.md](activitywatch-integration.md) |
| 情感系统 | [emotion-system.md](emotion-system.md) |
| 陪伴策略（创新点 2） | [innovation-2-companion-policy.md](innovation-2-companion-policy.md) |
| 邮件 | [mail.md](mail.md) |
| 开发与测试 | [dev-testing.md](dev-testing.md) |
| 排错 | [troubleshooting.md](troubleshooting.md) |
| 项目审查记录 | [project-review-2026-11-04.md](project-review-2026-11-04.md) |
| 性能实测 | [performance-audit-2026-10-20.md](performance-audit-2026-10-20.md) |
| 与 qq-bridge 对照 | [comparison-with-qq-bridge.md](comparison-with-qq-bridge.md) |
| 在线 Demo | [demo/](demo/) |

---

## 附：数据与隐私边界

| 数据 | 存储位置 | 是否出本机 |
|------|----------|-----------|
| 对话记录 | 本地 SQLite | 否（除非你把模型换成云端 API，那一段自然会出机） |
| 长期记忆 | 本地 Chroma + SQLite（sidecar 数据目录） | 否 |
| Token 账本 | `data/token-usage.jsonl` | 否 |
| 活动感知 | ActivityWatch 自己的 bucket 库 | 否 |
| 邮件凭据 | `settings.json` / DPAPI 加密存储 | 否 |
| 对话内容 | 发往 `llm.base_url` 指定的模型服务 | **是**（取决于你用的模型服务） |

> 唯一会离开本机的是发往模型服务的内容。要完全本地化，把 `llm.base_url` 指向本机 Ollama 即可。
