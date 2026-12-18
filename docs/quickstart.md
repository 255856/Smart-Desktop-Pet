# 快速上手

## 前置

- Windows 10/11（项目以 Windows 为主，PyQt5 + Win32 API）
- Python 3.10+
- 按 [依赖说明](../requirements/README.md) 安装 `requirements/runtime.lock`；开发测试另装 `requirements/dev.lock`。
- LLM API Key（DeepSeek / OpenAI / 硅基流动 / MiniMax / Ollama 本地均可）
- 可选：[ActivityWatch](https://activitywatch.net/) 桌面客户端，桌宠能告诉你「过去 5 分钟在做什么」。详见 [activitywatch-integration.md](activitywatch-integration.md)

## 配 config

```powershell
# 在已克隆的项目根目录执行；已有配置请保留
Copy-Item config/examples/config.example.yaml config.yaml
# 编辑 config.yaml：填 llm.api_key（或改 base_url 用 Ollama）
```

运行依赖已包含 LangChain。桌宠只加载 Live2D，请配置 `pet.live2d.model_dir`，或启动后从设置选择有效模型。

## 启动

```powershell
python main.py
```

启动横幅会显示：角色名 / 模型 / Ollama 探测结果 / 工具数 / 记忆条数 / 数据文件落盘路径。

## 第一次对话

右键桌宠，在头顶输入「你好」并按回车。点「聊天记录」可打开完整聊天窗口。再次右键桌宠或按 Esc 可收起操作栏。

开启 `llm.stream` 且模型服务支持流式返回时，回复会在头顶气泡和聊天窗口逐步显示。自动朗读需另外在控制台启用。更多操作见[桌面交流与本地语音](desktop-conversation.md)。

真实对话需要配置可用的模型服务；未配置时会提示连接错误。在线 demo 的离线模拟可独立体验。

右键桌宠，选择「系统 → 打开控制台」配置模型、密钥与行为偏好。ActivityWatch 的启用和连接参数见控制台设置及 [接入说明](activitywatch-integration.md)。

## 配置 Live2D

`config.yaml`：

```yaml
pet:
  live2d:
    model_dir: "assets/live2d/超频猫猫完整版/超频猫猫"
    scale: 0.5
```

模型 profile 与五段配置见 [live2d-integration.md](live2d-integration.md)。

## 可选：切 GPT-SoVITS 本地 TTS

1. 下载整合包 [GPT-SoVITS-v2pro-20250604-nvidia50.zip](https://github.com/RVC-Boss/GPT-SoVITS)，解压到项目根的 `GPT-SoVITS-v2pro-20250604-nvidia50/`（目录名必须一致）
2. 把参考 wav + .lab 放到 `voice/<角色>/`
3. `config.yaml`：
   ```yaml
   character:
     tts_engine: gptsovits
     gptsovits_url: "http://127.0.0.1:9880"
     gptsovits_ref_audio: "voice/安可/zh_vo_Character_Encore_10_1.wav"
     gptsovits_prompt_text: "要小心哦，这里是很多羊咩故事发生的起点。"
   ```
4. 重启桌宠 → 后台自动拉起 TTS 服务（api_v2），失败自动重连

## 跑测试

```powershell
python -m pytest tests/ -q
python scripts/verify_features.py --no-gui
```

测试覆盖：统一模型适配、流式、确认、共享预算、可信结果、幂等反馈、记忆、Live2D、MCP 与控制台。
CI 在 Windows runner 跑（Qt / pywin32 / WMI 亮度 / 电量等都依赖 Windows 专有 API）。

## 接下来去哪

- 想让桌宠读你的活动窗口：装 [ActivityWatch](https://activitywatch.net/)，详见 [activitywatch-integration.md](activitywatch-integration.md)
- 想看 LLM / 工具调用的 trace：跑 Dashboard（`python -m app.modules.console.dashboard`），浏览器开 `http://localhost:8766`
- 想理解桌宠状态怎么影响 LLM 决策：读 [架构说明](architecture.md) 和 [情感系统](emotion-system.md)
- 想清空历史重新养一只桌宠：读 [数据初始化](data-reset.md)
- 想自定义 GPT-SoVITS 音色：参考 [tts-integration.md](tts-integration.md)
- 想写自己的 Live2D 模型 profile：参考 [live2d-integration.md](live2d-integration.md)
- 遇到问题：翻 [troubleshooting.md](troubleshooting.md)

本地网页聊天入口为 `http://127.0.0.1:8766/demo/`，需桌宠与控制台同时运行。危险操作在桌面聊天窗确认；网页停止或断连不会自动重试工具。
