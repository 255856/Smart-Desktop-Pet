# TTS Integration · 语音合成接入

## 语音引擎

控制台「声音 → 朗读偏好」中的「启用语音服务」是总开关。关闭并保存后，自动朗读、试听、唱歌及语音输入均禁用，应用启动和连接失败恢复也不会自动拉起 GPT-SoVITS。「自动朗读回复」只控制回复是否朗读，独立于总开关。

本机存在 `voice/大肥鱼/dfy_ref.wav` 和同名 `.lab` 时，会自动加入「大肥鱼」音色；也兼容 `dafeiyu_ref.wav/.lab`。选择小米引擎后再选用此卡片，会使用云端克隆并复用参考音频；本地模式继续使用 GPT-SoVITS。已有同名自定义音色会保留。

| 引擎 | 费用 | 音质 | 配置复杂度 | 适用场景 |
|------|------|------|-----------|---------|
| **edge-tts** | 无调用费 | 中 | 零 | 默认在线预置音色，无需本地模型 |
| **GPT-SoVITS** | 无 API 调用费，有本机算力成本 | 高（需要参考音频） | 中 | 本地自定义音色 |
| **MiniMax** | 按量付费，克隆另计 | 高 | 中（需平台 API Key） | 云端合成或克隆，不加载本地权重 |
| **小米 MiMo** | 当前限时免费 | 取决于参考音频 | 低（独立密钥） | 云端预置音色、零样本克隆和音色设计 |
| **OpenAI 兼容语音** | 按供应商计费 | 取决于模型 | 低（独立地址、密钥） | 支持 `/audio/speech` 的正式 API 或兼容服务 |

切换：

```yaml
# config.yaml
character:
  tts_engine: edge  # 可选 edge / gptsovits / xiaomi / minimax / openai
```

## edge-tts（默认）

无需额外配置，`tts_engine: edge` 即可。Windows 上会自动用 pygame 播放，缓存到 `assets/tts_cache/`。

它通过第三方 [edge-tts](https://github.com/rany2/edge-tts) 包访问 Edge 在线服务，
没有声音克隆，也不提供正式云 API 的可用性承诺。合成在云端完成，不需要启动 GPT-SoVITS。

## GPT-SoVITS（本地，免费）

### 准备

1. 下载整合包 [GPT-SoVITS-v2pro-20250604-nvidia50.zip](https://github.com/RVC-Boss/GPT-SoVITS)，解压到项目根目录的 `GPT-SoVITS-v2pro-20250604-nvidia50/`（目录名必须一致）
2. 准备参考音频：3~10 秒 wav + 同名 .lab 文本标注，放到 `voice/<角色>/`

### 启动 TTS 服务

桌宠启动时**自动**在后台拉起 api_v2 服务（端口 9880）。如需手动启动：

```powershell
# 项目根目录
scripts/windows/start_tts_api.bat
```

或直接：

```powershell
cd GPT-SoVITS-v2pro-20250604-nvidia50
runtime\python.exe api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS\configs\tts_infer.yaml
```

### 复用独立安装

如果已经在其他目录安装 GPT-SoVITS，不必为了桌宠再复制一套整合包。
先使用该安装的解释器、模型和推理配置启动 `api_v2.py`，再将
`character.gptsovits_url` 指向它。参考音频路径必须是服务所在机器可读取的路径，
跨目录使用时建议填绝对路径。

桌宠默认的自动启动入口和 `scripts/windows/start_tts_api.bat` 仍使用项目内整合包；
外部服务应先启动，默认 9880 端口已被监听时桌宠会复用它。
MCP 语音工具另读取养成配置中的 `voice.tts_url` / `voice.tts_start_cmd`，
使用独立安装时请一并设置，避免不同入口启动两套服务。

安装目录占用的是硬盘空间；服务运行并加载模型后才占内存和显存。
训练目录还可能包含自训权重、数据集和训练断点，不能仅根据目录名判断为可删除副本。

### 配置

```yaml
character:
  tts_engine: gptsovits
  gptsovits_url: "http://127.0.0.1:9880"
  gptsovits_ref_audio: "voice/安可/zh_vo_Character_Encore_10_1.wav"
  gptsovits_prompt_text: "要小心哦，这里是很多羊咩故事发生的起点。"
```

### 自愈重启

`GPTSoVITSTTS._synthesize()` 捕获 `ConnectError` / `ReadError` / `OSError` 后自动调 `app.main.start_tts_api_subprocess()` 重启服务，等模型加载完再重试。日志：

```
WARNING - GPT-SoVITS 连接失败，自动重启 api_v2…
INFO - TTS 服务已重启（pid=12345），等待模型加载…
```

## MiniMax（云端克隆）

### 准备

1. 开通 MiniMax 开放平台 API，取得语音接口可用的 API Key；聊天订阅不等于 API 额度。
2. 直接使用平台预置音色即可合成；克隆时再准备符合平台要求、具有使用授权的参考音频。
3. 合成和克隆分开计费，先查看[官方价格](https://platform.minimax.cn/docs/pricing/overview)。

### 自动克隆（启动时）

配置 `minimax_samples` 后，桌宠启动时会调用内置克隆接口；音色 ID 和样本指纹未变则跳过。
仅试听预置音色时不要配置样本，避免启动时上传音频和创建克隆音色。

### 配置

```yaml
character:
  tts_engine: minimax
  minimax_api_key: "你的 MiniMax API Key"
  minimax_base_url: "https://api.minimax.cn/v1"
  minimax_model: "speech-2.8-turbo"  # 按账号可用模型填写
  minimax_voice_id: "female-shaonv"  # 也可填写手动克隆得到的 ID
  # minimax_samples: "voice/你的角色" # 启用启动时自动克隆
```

语音地址独立于 `llm.base_url`，聊天仍可使用其他供应商。
`minimax_api_key` 留空会兼容复用 `llm.api_key`，只有同一 MiniMax 账号时才适用。
控制台里保存过的引擎和音色选择会覆盖 YAML 中对应的默认值，改配置后应在声音页确认当前引擎。

### 手动克隆

```powershell
python scripts/voice/clone_voice.py --voice-id my_pet_voice --samples "voice/你的角色"
```

支持音频文件列表或目录。密钥优先取 `MINIMAX_API_KEY` 环境变量，其次取本机配置；
可用 `--config`、`--base-url` 覆盖配置路径和服务地址。命令会上传样本，成功后显示实际音色 ID，
将其填入 `character.minimax_voice_id`，无需再配置自动克隆。

## 其他云端方案

小米、MiniMax 和 OpenAI 兼容协议已接入，控制台只显示当前引擎的参数。
每个供应商分别保存地址、密钥、模型和音色；切换服务不会混用其他供应商的凭据。
密钥留空保留，普通接口只返回掩码。控制台保存的语音连接参数与密钥会同步到
本机 `config.yaml` 的 `character` 段，并在 `settings.json` 中缓存以供运行时使用。
两个文件均包含私人配置，不应提交到 GitHub。密钥默认显示圆点，点击眼睛后才读取原值。
接口格式不同，不能只修改 MiniMax 的地址。
价格与额度于 2026-11-19 核对，最终以账号页面和供应商计费规则为准。

| 服务 | 克隆 | 价格或免费范围 | 接入状态 |
| --- | --- | --- | --- |
| [小米 MiMo 官方](https://mimo.mi.com/docs/price/pay-as-you-go) | 支持克隆与音色设计 | `mimo-v2.5-tts`、`mimo-v2.5-tts-voiceclone`、`mimo-v2.5-tts-voicedesign` 均限时免费 | 已接入，选择小米引擎 |
| [Tokenpapa 的 MiMo](https://tokenpapa.ai/pricing/mimo-v2.5-tts) | 列有 `mimo-v2.5-tts-voiceclone` | 公开页当前列输入、输出 $0；需核对账号额度、限流和活动期限 | 使用小米兼容协议、自定义地址及 bearer 鉴权；未做该网关的真实请求验证 |
| [阿里百炼 CosyVoice](https://help.aliyun.com/zh/model-studio/model-pricing) | 支持，[创建音色免费](https://help.aliyun.com/zh/model-studio/voice-cloning-user-guide) | 北京地域 v3.5-flash 为 0.8 元/万计费字符；1 万字符试用，有效期 90 天 | 需新增 DashScope 适配 |
| [硅基流动 CosyVoice2](https://www.siliconflow.cn/pricing) | 支持参考音频克隆 | 0.05 元/千 UTF-8 字节；中文汉字通常占 3 字节，不能直接当成千汉字 | 需新增 `/audio/speech` 适配 |
| [Azure Speech F0](https://azure.microsoft.com/zh-cn/pricing/details/speech/) | 免费档使用预置音色 | 神经网络 TTS 每月 50 万字符免费；不含免费克隆 | 需新增 Azure 适配 |

Tokenpapa 行的标价属于网关；小米官方也标注限时免费，均不代表永久免费。
MiniMax 的 turbo 现价为 2 元/万计费字符，但官方将一个汉字按两个字符计；
克隆音色首次用于合成另收 9.9 元，不能只比较表面单价。

希望先试云端克隆时，可优先体验 MiMo 官方限时免费接口：
`POST https://api.xiaomimimo.com/v1/chat/completions`，请求头使用 `api-key`。
按[官方语音指南](https://mimo.mi.com/docs/quick-start/usage-guide/audio/speech-synthesis-v2.5)
传入待合成的 assistant 文本，读取 `choices[0].message.audio.data` 的 Base64 音频。
克隆模型还需传入参考音频，支持 mp3/wav，编码后的参考数据不得超过 10 MB。
桌宠已复用播放、缓存和口型钩子；云端模型不会启动本地 GPT-SoVITS。
“念给我听”的 MCP 工具也会使用所选的小米、MiniMax 或 OpenAI API，保留后台合成、语音条完成后点播的行为。
唱歌与翻唱继续使用本地 RVC，切换 TTS 不会把翻唱改成云端朗读。

在控制台「声音」选择「小米 MiMo / 兼容网关」，填写密钥与模型并保存：

```yaml
character:
  tts_engine: xiaomi
  xiaomi_base_url: https://api.xiaomimimo.com/v1
  xiaomi_api_key: "你的语音 API Key"
  xiaomi_auth: api-key   # 兼容网关按文档选择 bearer
  xiaomi_model: mimo-v2.5-tts-voiceclone
  xiaomi_ref_audio: voice/大肥鱼/dfy_ref.wav
  xiaomi_instruction: 用自然、轻快的中文语气说话。
```

克隆复用的是参考音频，不是上传 GPT-SoVITS 训练权重，听感不保证与本地模型完全相同。
如果声线偏离，可优先试听同一说话人的另一段清晰连续原录音；较长或多段拼接不保证更像。
避免同时更改参考音频、风格和语速，先用相同台词对照试听。额外指定年龄、音高或另一种声线可能干扰克隆。
「克隆参考音频」手填路径会用于当前音色的朗读和试听；清空后恢复使用音色卡片的原始参考。
克隆模式固定使用保存的参考和风格指令，忽略情绪标签带来的隐式变速、变调。
聊天工具与试听复用同文音频缓存，并统一处理响度；不同文本仍可能受云端零样本生成的
随机性影响。完成的语音会附在对应聊天消息下，关闭窗口或重启后仍可点击播放，
不会重播旧的成功通知。
预置模型用 `xiaomi_voice` 指定音色 ID；`voicedesign` 模型在 `xiaomi_instruction` 描述声音。
OpenAI 兼容引擎使用 `openai_tts_base_url/api_key/model/voice/instruction`，
服务必须支持 `/audio/speech` 和 WAV 输出。此协议不支持直接复用本地克隆音频。
不支持风格指令的模型（如 `tts-1`）请将 instruction 留空。

可先单独验证预置音色：在本机环境设置 `MIMO_API_KEY` 后运行以下 Python 示例，
输出写入忽略的测试产物目录。此示例只独立验证语音 API，不修改桌宠设置。

```python
import base64
import os
from pathlib import Path

from openai import OpenAI

client = OpenAI(
    api_key=os.environ["MIMO_API_KEY"],
    base_url="https://api.xiaomimimo.com/v1",
)
result = client.chat.completions.create(
    model="mimo-v2.5-tts",
    messages=[
        {"role": "user", "content": "用自然、轻快的中文语气说话。"},
        {"role": "assistant", "content": "你好，我是你的桌宠，今天也一起加油吧。"},
    ],
    audio={"format": "wav", "voice": "mimo_default"},
)
output = Path("tests/_artifacts/voice/mimo-sample.wav")
output.parent.mkdir(parents=True, exist_ok=True)
output.write_bytes(base64.b64decode(result.choices[0].message.audio.data))
print(output.resolve())
```

## 流式输出 + TTS 同步

`_on_chunk` 在每个 token 收到时：

1. 累积到 `current_bot_msg.content`
2. 调 `sanitize_text()` 剥离推理痕迹 / 英文独白 / emoji
3. emit `streaming_chunk(sanitized)` → 桌宠头顶气泡 + 口型
4. 模型 done 后发整段 `final_answer` → 触发 TTS 合成

详见 `app/ui/chat_window/` 的流式处理及 `app/modules/voice/voice.py` 的播放钩子。

## 参考音频 3~10 秒限制

GPT-SoVITS 强约束：参考音频长度超出范围会报「参考音频在3~10秒范围外」。用 ffmpeg 截：

```powershell
ffmpeg -i input.wav -ss 00:00:01 -t 5 -c copy ref.wav
```

## 中文路径

GPT-SoVITS 服务端在 Windows 下通常能识别中文路径，但保险起见用纯英文文件名的 `.lab` 与 `.wav`。

## 唱歌与翻唱的本机检测

打开「声音 → 服务、参考音频与唱歌设置」，可以分别查看音色权重、RVC 解释器、推理程序、脚本和人声分离模型。音色权重数量包含训练时保留的不同版本。指定音色、项目的 `models/rvc/weights` 和安装目录的 `assets/weights` 都会参与检查，同名文件只显示一次。

如果显示「已找到指定音色，缺少独立解释器、推理程序」，请保留现有音色和索引。要恢复唱歌，需要恢复原来的独立 RVC 环境，并核对 `rvc.python` 和 `rvc.root` 是否指向实际解释器与程序目录。只放有权重的文件夹无法执行推理。缺少必要文件时，应用会在提交任务前给出提示，不会自动安装或下载模型。

「文件齐全」只说明本机文件检查通过。解释器自检和实际合成结果会分别显示。朗读使用单独的语音引擎，仍可独立配置。
