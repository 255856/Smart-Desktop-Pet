# 桌面宠物 · Smart Desktop Pet

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python&logoColor=white)](https://www.python.org)
[![PyQt5](https://img.shields.io/badge/UI-PyQt5%2BWebEngine-41CD52?logo=qt&logoColor=white)](https://riverbankcomputing.com)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-pytest-brightgreen?logo=pytest)](tests/)

[Live2D 在线 Demo](https://255856.github.io/Smart-Desktop-Pet/) · [完整文档](docs/)

> 一个住在桌面上的 AI 伙伴：会记住你、主动搭话、调用工具、跟你下棋。

## 它能做什么

| | |
|---|---|
| **聊天** | 双后端（LangChain / 自研 ReAct）· 逐句上屏 · 语音条 · 表情包 |
| **记忆** | 独立 sidecar（向量 + BM25 + 精排）· 自我认知 / 价值观 / 程序性分区 |
| **主动** | 定时冒泡：按记忆 / 最近对话 / 你在做什么 / 自己的念头轮换选话题 |
| **工具** | 77 个（67 个内置 + 10 个基础 MCP 工具；可额外接入 MCP 服务） |
| **养成** | 等级 / 心情 / 饱食 / 好感度 —— 状态会真的影响它怎么答你 |
| **游戏** | 五子棋 / 中国象棋 / 狼人杀 |

## 跑起来（5 分钟）

```bash
git clone <repo> && cd desktop-pet
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
cp config/examples/config.example.yaml config.yaml     # Windows: copy config/examples/config.example.yaml config.yaml
# 填 llm.api_key（MiniMax / OpenAI 兼容），然后：
python main.py
```

依赖分层、开发环境和旧环境兼容方式见 [requirements/README.md](requirements/README.md)。双击启动入口优先使用 `.venv`；再次启动会唤醒现有窗口。

启动会顺带拉起**记忆 sidecar**（:8788）与 **控制台**（:8766）。

可选：

- **Live2D 渲染**：装 `PyQtWebEngine`（约 250MB），否则退回 sprite 渲染；
- **联网搜索**：在 `config.yaml` 填 `brain.tavily_api_key`（不给就走 DuckDuckGo 降级）；
- **ActivityWatch 活动感知**：装 ActivityWatch，它就能知道你正在忙什么。

## 配置

`config.yaml`（照着 `config/examples/config.example.yaml` 改）常用几项：

| 键 | 说明 |
|---|---|
| `llm.api_key` / `llm.model` | 模型与 key |
| `character.character_file` | 人设：`characters/xiaoxi.yaml`（小汐）/ `xiaoxiao.yaml`（小晓）/ `dfy.yaml`（大肥鱼） |
| `brain.tavily_api_key` | 联网搜索用 Tavily |
| `window.scale` | 桌宠大小 |
| `brain.backend` | `standard`（LangChain）或 `lightweight`（ReAct） |

完整字段见 [docs/config-reference.md](docs/config-reference.md)。

## 模型与技能（都在项目里）

| 东西 | 位置 | 说明 |
|---|---|---|
| RVC 权重 / 索引 | `models/rvc/weights/`、`models/rvc/indices/` | 大肥鱼音色（5 个 .pth + 1 个 .index） |
| RVC F0 / 编码器 | `models/rvc/rmvpe/`、`hubert_base/`、`pretrained_v2/` | 音高提取与内容编码 |
| 人声分离模型 | `models/rvc/pymss_weights/` | 翻唱前分离人声 |
| RVC 脚本 | `scripts/rvc/rvc_sing.py`、`rvc_fetch.py` | 唱歌 / 下载+分离 |
| TTS 权重 | `GPT-SoVITS-*/` | GPT-SoVITS 本体与音色权重 |
| 参考音频 | `voice/<角色>/` | 各角色的参考音色 |
| 技能 | `skills/*.md` | 行为覆盖包，模型用 `use_skill` 自己取 |

> `models/` 体积大，**不进版本库**（`.gitignore`）；目录结构写在 `docs/config-reference.md`。
> RVC **代码本体**（WebUI + 它的 venv）仍在本机 RVC 安装目录里 —— 那是别人的项目，不搬。

## 目录结构

```text
app/
  agents/            Agent、模型接口、提示词与工具
  modules/           按功能划分：pet / chat / mail / voice / games / console …
    console/static/  控制台前端，与 FastAPI 后端一起维护
  infra/             Live2D / sprite 渲染、MCP 等外部适配
  core/              公共配置、日志、平台设施
  ui/                Qt 窗口和控件
  main.py            桌面应用装配与启动
memory_sidecar/      独立记忆服务
characters/         人设与风格约束
assets/ models/ voice/  本机素材与模型
requirements/       运行和开发依赖
scripts/ tests/ docs/  脚本、测试与文档
```

详细职责、依赖方向和旧目录映射见 [架构说明](docs/architecture.md)。

## 常用命令

```bash
python -m pytest -q                      # 跑默认测试，slow 用例需加 --run-slow
python scripts/verify_features.py         # 特性自检（82 项）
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
| 语音接入 | [docs/tts-integration.md](docs/tts-integration.md) |
| 活动感知 | [docs/activitywatch-integration.md](docs/activitywatch-integration.md) |
| 排错 | [docs/troubleshooting.md](docs/troubleshooting.md) |
| 开发与测试 | [docs/dev-testing.md](docs/dev-testing.md) |
| 与 qq-bridge 的对照 | [docs/comparison-with-qq-bridge.md](docs/comparison-with-qq-bridge.md) |

## 已知限制

- **联网搜索**要 Tavily key 才稳（免 key 的 DuckDuckGo 在部分网络下连不通）；
- **语音**依赖本机 GPT-SoVITS 服务（:9880），未启动时只出文字；
- **Live2D** 需要 `PyQtWebEngine`；没有就退回 sprite。

## 许可

[MIT](LICENSE)
