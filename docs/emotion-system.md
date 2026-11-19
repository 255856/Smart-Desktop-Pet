# 情绪系统

## 11 个 Emotion 枚举

```python
# app/modules/voice/character.py
class Emotion(str, Enum):
    IDLE       = "idle"
    HAPPY      = "happy"
    SAD        = "sad"
    ANGRY      = "angry"
    SURPRISED  = "surprised"
    SCARED     = "scared"
    CONFUSED   = "confused"
    SHY        = "shy"
    PROUD      = "proud"
    THINKING   = "thinking"
    TALKING    = "talking"
```

8 个表情（happy / sad / angry / surprised / scared / confused / shy / proud）由 LLM 回复末尾标签驱动，3 个过程态（idle / thinking / talking）由 Agent / UI 切换。

## 标签解析

模型回复末尾应保留 `[happy]` / `[shy]` / `[thinking]` / `[sad]` / `[surprised]` / `[angry]` / `[love]` 之一（见 `app/agents/prompting/prompt_layer.py: CHINESE_SYSTEM_SUFFIX`）。

`parse_reply(text)` 走 3 层兜底：

1. 正则提取末尾标签：`r"\[(happy|sad|angry|surprised|scared|confused|shy|proud|thinking|talking|love)\]"`
2. 关键词匹配：`guess_emotion()` 关键词 → 情绪映射（例「生气」「愤怒」→ angry）
3. fallback：默认 IDLE

## 与 Live2D 模型 profile 的对接

`assets/live2d_profiles/*.model.yaml` 的 `emotions` 段：

```yaml
emotions:
  happy:    [心心眼, 微笑]
  sad:      [哭哭眼, 泪眼]
  shy:      [脸红]
  surprised: [四周星星]
```

模型缺少对应能力时跳过表达，不使用帧动画兜底。

## 过程态切换

- THINKING：Agent 开始调用工具 → 桌宠切到 `thinking` 动画（随机 `thinking` 或 `thinking_2` 循环）
- TALKING：TTS 合成完成开始播放 → `on_speak_start` 钩子 → 桌宠切到 `talking`；播放结束 `on_speak_end` → 回 idle
- IDLE：默认；持续 60 秒触发「特殊待机」（歪头 / 打哈欠 / 摇尾巴）

## 桌宠状态 → 表情（创新点 2 联动）

桌宠以心情、饱食、好感、等级作为决策维度。状态变更经主线程统一通知 Live2D，显示状态条与否不影响表达。模型缺少动作时跳过，沿用视线、口型和动作优先级。

权限、预算、主动行为与动态提示词使用同一份不可变快照：

- 连续值 `<33` 为 LOW、`33≤x<67` 为 MID、`≥67` 为 HIGH；离开 LOW 要回到 40，离开 HIGH 要降到 60。等级 1–4 / 5–7 / 8–10 分档。
- SAFE/LOW 遵守基础权限；中风险在心情和饱食同时 LOW 时暂停，其他任一心情/饱食/好感 LOW 时要求确认。高风险仍确认，好感不能授权。
- 等级 LOW 预算系数 0.8，心情或饱食 LOW 为 0.6，同时命中取更小值；不扩大用户硬上限，父子任务共享计数。
- 低心情或低饱食主动间隔乘 2、每日最多 2 次，普通最多 6 次。禁用、睡眠、免打扰、专注或聊天时不主动打断；同类饥饿提示至少间隔 120 分钟。

完整工具任务成功默认心情 +8、好感 +1、经验 +20；实际执行失败 -3 / -0.5 / 0。有效闲聊 +0.5 / +0.1 / 0，每 60 秒至多一次，每日心情 +3、好感 +1。取消、等待确认、用户拒绝、策略拦截、未知或提供方错误为中性；部分完成不冒充完整成功。任务经验每日最多 200，同一任务证据 10 分钟内不重复计奖。主动、自查询和照料操作不获得任务经验。

上述权重是可配置的工程参数。结果经根请求归约、持久回执去重和主线程应用，下一轮再读取新版本；模型自然语言中的承诺不能代替工具执行证据。详见 [配置参考](config-reference.md) 与 [架构](architecture.md)。

## 强制输出中文 + 标签

`CHINESE_SYSTEM_SUFFIX` 在 system prompt 末尾追加：

1. 唯一允许的输出语言是简体中文。禁止出现英文/日文/韩文整段、禁止英文工具独白
2. 禁止使用任何 emoji 表情、图标符号和装饰性符号
3. 回复末尾保留一个情绪标签：[happy] / [shy] / [thinking] / [sad] / [surprised] / [angry] / [love] 之一
4. 简短自然（1~3 句），不要解释你在做什么、不要列 bullet、不要 markdown 标题
5. 工具调用只能通过工具 schema 完成

`sanitize_text()` 在流式 + final 双重清洗：剥 `<think>` 标签、剥 emoji、剥尾部英文段落（CJK 占比 < 30%）。
