# config.yaml 全字段

复制 `config/examples/config.example.yaml` 为 `config.yaml` 后填 `llm.api_key` 即可启动。详细字段含义见下。

## multimodal（远程媒体生成）

在控制台「配置 → 媒体生成 · 远程 API」填写地址、密钥和模型；也可编辑 `config.yaml`。保存后下一次生成生效，无需重启桌宠。启动项目只启动已有桌宠服务，不会启动 ComfyUI，不需要下载生成模型或配置工作流。

```yaml
multimodal:
  enabled: true
  provider: minimax
  base_url: https://api.minimax.cn/v1
  api_key: "填入具有多模态权限的 API Key"
  image_model: image-01
  aspect_ratio: "1:1"
  video_model: MiniMax-H3
  video_resolution: "768P"
  video_timeout_s: 600
  audio_model: speech-2.8-hd
  audio_voice_id: female-yujie
```

地址按所在区域或套餐文档填写；已有 `https://api.minimaxi.com/v1` 配置继续兼容。地址与密钥均支持独立填写，留空时兼容继承聊天 `llm` 段。环境变量 `MULTIMODAL_BASE_URL` / `MULTIMODAL_API_KEY` 优先于聊天回退，低于显式多模态配置。MiniMax 订阅 Key 是否包含图像、视频、语音权限，须按套餐核对；鉴权失败时可在此单独填写多模态 Key，不必更换聊天配置。控制台密钥输入留空保留原值，接口只回报是否配置及来源。

| 字段 | 含义 |
|---|---|
| `provider` | `minimax` 使用 MiniMax 官方协议；`openai` 使用兼容协议；旧配置省略时按地址域名识别 |
| `image_model` | `image-01` / `image-01-live`，留空隐藏图片生成入口 |
| `aspect_ratio` | 默认 `1:1`；图片工具显式传入 `size` 时优先使用尺寸，MiniMax `image-01` 宽高须在 512–2048 且为 8 的倍数 |
| `video_model` | MiniMax H3 系列，留空隐藏视频生成入口 |
| `video_resolution` | H3 标准版：`768P` / `2K`；Highspeed、Lite、Max：`480P` / `768P`；兼容旧的小写 `768p` |
| `video_base_url` | 可选，视频单独的 API 根地址；省略时继承 `base_url`，程序自动选择 `/v2` 端点 |
| `video_timeout_s` | 视频任务等待预算，5–900 秒，默认 600；超时不代表远程任务已取消，避免重复提交产生费用 |
| `audio_model` | `speech-2.8-hd` 等调用语音接口；`music-3.0` / `music-2.6` 等调用音乐接口并按描述生成歌词；留空隐藏入口 |
| `audio_voice_id` | 远程语音音色 ID，仅用于语音 API，不修改桌宠已有本机音色 |

旧版 `multimodal.enabled` 与三个 `*_model` 字段，以及直接注入工具的平铺参数继续兼容。`provider: comfyui` / 本地工作流不再受支持，需改成上述 API 配置。生成产物写入 `assets/uploads/`，聊天引用本地文件，避免链接过期。媒体生成开关只控制 `generate_image` / `generate_video` / `generate_audio`，桌宠朗读与本机翻唱仍由原有语音服务开关控制。

接口依据：[文生图](https://platform.minimaxi.com/docs/api-reference/image-generation-t2i)、[创建 H3 视频任务](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-create)、[查询视频任务](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-query)、[语音合成](https://platform.minimaxi.com/docs/api-reference/speech-t2a-http)、[音乐生成](https://platform.minimaxi.com/docs/api-reference/music-generation)。

## llm（大模型 API）

| 字段 | 默认 | 说明 |
|------|------|------|
| `base_url` | `https://api.deepseek.com/v1` | OpenAI 兼容协议地址。Ollama 用 `http://127.0.0.1:11434/v1` |
| `api_key` | `PUT-YOUR-API-KEY-HERE` | Ollama 时填任意非空字符串 |
| `model` | `deepseek-chat` | 推荐中文：`deepseek-chat` / `MiniMax-M3` / `abab6.5s-chat` / `qwen3.5:4b` |
| `stream` | `true` | 流式输出（关闭会丢流式体验） |
| `temperature` | `0.8` | 0~1，越高越发散 |
| `max_tokens` | `1024` | 单次回复上限 |
| `timeout` | `60` | 秒，请求超时 |
| `reasoning_effort` | —（不传） | 仅 OpenAI o1/o3 等推理模型支持：`low` / `medium` / `high` |
| `project_dirs` | `[]` | 沙箱工具额外放行的项目目录白名单（默认只给用户家目录） |

## character（角色）

| 字段 | 默认 | 说明 |
|------|------|------|
| `name` | `小汐` | 桌宠名字（影响 system prompt） |
| `persona` | 长字符串 | 人设，会拼到 system prompt |
| `character_file` | `characters/xiaoxi.yaml` | 角色文件路径（相对项目根）；角色的 name / persona 从这里读 |
| `tts_enabled` | `true` | 是否朗读 |
| `tts_voice` | `zh-CN-XiaoxiaoNeural` | edge-tts 中文女声 |
| `tts_engine` | `edge` | `edge` / `gptsovits` / `xiaomi` / `minimax` / `openai` |
| `gptsovits_*` | — | GPT-SoVITS 引擎配置，见 [tts-integration.md](tts-integration.md) |
| `minimax_*` | — | MiniMax 引擎配置 |
| `minimax_base_url` | `https://api.minimax.cn/v1` | 独立的语音 API 地址，不继承聊天服务地址 |
| `xiaomi_*` | — | 独立地址、密钥、模型、预置音色、克隆参考音频、风格指令和鉴权方式，见[语音接入](tts-integration.md) |
| `openai_tts_*` | — | 支持 `/audio/speech` 的服务地址、密钥、模型、音色和可选风格指令 |
| `voices` | `[]` | 可切换音色列表（`name` / `ref_audio` / `prompt_text` / `edge_voice`） |
| `current_voice` | —（空 = `voices[0]`） | 当前默认音色 |

## window（桌宠窗口）

| 字段 | 默认 | 说明 |
|------|------|------|
| `start_x` / `start_y` | `200` / `200` | 启动位置（左上角偏移） |
| `scale` | `0.6` | 缩放，0.4~0.8 推荐 |
| `always_on_top` | `true` | 桌宠置顶 |
| `show_in_taskbar` | `false` | 是否在任务栏显示 |

## reminder（提醒）

| 字段 | 默认 | 说明 |
|------|------|------|
| `enabled` | `true` | 是否启用 |
| `data_file` | `reminders.json` | 持久化路径 |

## app（启动）

| 字段 | 默认 | 说明 |
|------|------|------|
| `open_chat_on_start` | `false` | 启动时自动开聊天窗 |
| `start_minimized` | `false` | 启动时最小化到托盘 |
| `log_level` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

## asr（语音输入）

| 字段 | 默认 | 说明 |
|------|------|------|
| `enabled` | `false` | 是否启用 ASR（默认关闭：启动慢、占内存、识别卡主线程） |
| `model_size` | `base` | `tiny` / `base` / `small` / `medium` / `large-v3` |
| `language` | `zh` | `zh` / `en` |

## brain（智能中枢）

| 字段 | 默认 | 说明 |
|------|------|------|
| `tools_enabled` | `true` | 允许模型调用工具 |
| `memory_file` | `data/memory.json` | **已弃用**：长期记忆走后端 sidecar 进程（`app/agents/memory/memory_client.py`，默认 `http://127.0.0.1:8788`，卡片落 `data/memory_sidecar/cards.json`），这个字段现在没人读 |
| `proactive_enabled` | `true` | 空闲主动搭话 |
| `proactive_min_minutes` | `25` | 主动搭话随机间隔下限 |
| `proactive_max_minutes` | `45` | 主动搭话随机间隔上限 |
| `tavily_api_key` | — | `web_search` 的 Tavily key（留空降级 DuckDuckGo） |
| `langchain.*` | — | 唯一 Agent 执行配置：`max_model_requests=24`、`max_tool_calls=64`、`tool_budget_seconds=240`、`max_subtasks=2` 为硬上限，允许设 0，状态只会收紧；整体超时 `request_timeout_seconds=600` 必须大于 0。`max_iterations` 是兼容字段，实际图步数上限随模型请求额度推导。`enable_checkpointer`、`checkpoint_db` 控制会话持久化。 |
| `langchain.project_orchestration` | `true` | 显式项目请求使用外层 LangGraph 编排；普通聊天不额外规划 |
| `langchain.project_max_steps` | `4` | 每份项目计划的步骤上限，范围 1～6 |
| `langchain.project_max_replans` | `1` | 验收失败后最多调整次数，范围 0～2；共用根预算 |

## pet（渲染器）

| 字段 | 默认 | 说明 |
|------|------|------|
| `live2d.model_dir` | `""`（代码默认空；示例配置写 `assets/live2d/bingtang/bingtang`） | Live2D 模型根目录 |
| `live2d.hide_watermark` | `true` | 是否隐藏模型自带水印（公开分发建议保持 `false`） |
| `live2d.random_expression` | `true` | 挂机随机表情 |
| `live2d.random_expression_min_s` / `max_s` | `25` / `70` | 随机间隔秒数 |
| `live2d.max_fps` | `24` | 渲染帧率上限 |
| `live2d.idle_fps` | `12` | 静置（没人看）时的降帧上限 |

详细 Live2D 配置见 [live2d-integration.md](live2d-integration.md)。

桌面显示默认将 PNG 贴图的最长边限制为 2048 像素，保持宽高比与透明通道，
原模型文件不变。派生缓存位于系统临时目录的 `desktop-pet/live2d-textures/`，
可以在退出后删除，下次自动重建。需要放大展示时，可在启动前设置环境变量
`DESKTOP_PET_LIVE2D_TEXTURE_LIMIT=4096`；设置为 `0` 使用原图，占用会相应增加。
Live2D 的模型计算与绘制共用帧率限制，隐藏到托盘时一并暂停。

语音识别模型在首次按麦克风时加载，首次识别会稍慢；纯文字聊天和云端语音合成
不加载本地 Whisper。记忆向量模型按需加载，内置精排模型在检索候选达到 12 条时
才加载；少量记忆仍保留向量、词面融合与状态加权排序。

## companion（状态自适应配置）

不在 `config.yaml` 里，默认读 `app/core/configuration/companion_config.yaml`，本机覆盖保存在 `data/companion_config.yaml`：

| 段 | 作用 |
|---|---|
| `satiety` / `mood` / `level` / `favor` | 4 维状态 (satiety/mood/favor/level) 的 minimum/maximum/initial |
| `quantize` | 三档离散化阈值（LOW/MID/HIGH 分界 + hysteresis 防抖） |
| `leveling` | 到达等级 L 的累计经验 `ceil(base * (L-1)^exp)`；默认 Lv2=100、Lv10=2700 |
| `time_decay` | 单一在线计时通道，按小时配置体力/饱食/饮水/心情与睡眠恢复；离线不补扣 |
| `event_hooks` | 真实任务成功/失败、有效闲聊及用户照料的增量；拒绝和取消不处罚 |
| `feedback_limits` | 闲聊与照料冷却，成功/失败独立每日心情与好感额度、任务经验上限、证据冷却、回执保留天数 |
| `proactive_policy` | 状态差时的主动间隔系数、每日上限和饥饿提示冷却 |
| `persistence` | 数值持久化（落 `data/pet_state.json`，写入防抖 5s） |
| `trace` | 决策 trace 日志（落 `data/companion_log.txt`） |
| `tool_unlock` | 等级解锁表；MCP 默认 Lv8，`mcp_levels` 可按服务覆盖；目录只统计实际注册且白名单允许的工具 |
| `tool_allowlist` | 执行期白名单（`exact` 精确名 + `prefixes` 前缀桶，覆盖全部 75 个工具） |
| `cost_budget` | 每轮 token 预算与告警节流（`input_tokens_per_turn` / 告警最短间隔） |
| `context_compaction` | 上下文压缩（用量到 80% 触发摘要，保留最近 16% 原文 + 最新 8 条） |
| `voice` | 语音行为（`auto_read` 是否自动朗读 / `mcp_enabled` 是否注册 voice MCP server / 产物目录 / TTS 地址） |
| `reply_pacing` | 逐句出气泡的间隔（`min_gap_ms` ~ `max_gap_ms`） |
| `output_budget` | 输出档位预算（`short` / `medium` / `long`，下限 `floor`） |

数值公式、阈值和事件钩子权重在 YAML 中配置。状态如何参与决策见 [情感系统](emotion-system.md)，模块职责见 [架构说明](architecture.md)。

## MCP servers（mcp_servers.yaml）

仓库根的 `mcp_servers.yaml` 控制外部 MCP server 启停：

| name | 默认 | 说明 |
|------|------|------|
| `fs` | enabled | stdio JSON-RPC，`-m app.infra.mcp.filesystem_server`（文件沙箱，3 个工具） |
| `voice` | enabled | 本机语音（念一段话 / 按旋律唱 / 查本机音色），`-m app.infra.mcp.voice_server`（3 个工具） |
| `aw` | disabled（示例默认关） | ActivityWatch 活动感知，`-m app.infra.mcp.activitywatch_server`（4 个工具），详见 [activitywatch-integration.md](activitywatch-integration.md) |

要扩到第四台 server 在 `mcp_servers.yaml` 加一段 `- name: ...` 即可。

## data/ 运行时数据

| 文件 | 用途 | 何时创建 |
|------|------|----------|
| `data/memory_sidecar/cards.json` | 长期记忆卡片（sidecar 唯一真值；同目录 `chroma/` 是派生索引） | 首次 `remember_fact` |
| `data/traces.db` | Agent Trace（SQLite） | 首次 Agent 调用 |
| `data/chat_history.db` | 聊天历史（SQLite） | 启动后首次聊天 |
| `data/companion_log.txt` | 创新点 2 决策 JSON-line 落盘 | 首次 `lookup_decision` |
| `data/dashboard.log` | Dashboard 子进程日志 | 启动过 Dashboard |
| `data/pet_state.json` | 桌宠状态存档（等级/金币/好感/心情/饱食） | 启动后自动 |
| `data/live2d_scenes/<model>.json` | Live2D 18 场景配置覆盖 | 自定义后 |

**备份整个项目** = `data/` + `settings.json` + `mcp_servers.yaml` + `app/core/configuration/companion_config.yaml`。

功能自检默认报告写入系统临时目录的 `desktop-pet-feature-check.txt`；指定项目内输出时使用
`python scripts/verify_features.py --no-gui --output tests/_artifacts/feature-check.txt`。
评测结果与自检报告属于可再生成的开发产物，不属于用户存档，也不提交到仓库。
