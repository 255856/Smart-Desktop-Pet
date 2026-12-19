# Live2D Integration · Live2D 模型接入

## 概述

桌宠运行时仅支持 Live2D（Cubism 4 + pixi-live2d-display）。配置模型：

```yaml
# config.yaml
pet:
  live2d:
    model_dir: "assets/live2d/超频猫猫完整版/超频猫猫"
    scale: 0.5
    random_expression: true       # 挂机随机表情
    random_expression_min_s: 25
    random_expression_max_s: 70
    max_fps: 30                   # 渲染帧率上限
```

依赖：`pip install PyQtWebEngine`。

右键桌宠后，点下方的「自定」可以切换模型支持的表情、发型、配件及外观。点「面板」可打开完整的陪伴、装扮和消息页。外观选择保存在本机 `settings.json` 的 `live2d_appearance` 中，按模型绝对目录区分，下次加载同一模型时恢复。情绪和一次性动作继续由对话、状态及场景触发，不作为重启后的固定外观。

## 模型目录结构

```
超频猫猫/
├── 超频猫猫.model3.json         # Cubism 4 模型定义
├── 超频猫猫.moc3                # 编译后的二进制
├── *.png                        # 贴图
├── Expressions/                 # 表情（可选，模型注册过的）
│   └── *.exp3.json
├── motions/                     # 动作（可选）
└── *.model.yaml                 # 模型 profile（本项目约定）
```

如果模型目录没有 `*.model.yaml`，渲染器会用启发式 fallback 自动分类（见下）。

## `*.model.yaml` 五段配置

放在模型根目录或 `assets/live2d_profiles/` 模板库里。模板示例见 `assets/live2d_profiles/bingtang.model.yaml` 和 `超频猫猫.model.yaml`。

### 1. emotions（标签驱动）

把模型回复末尾的 `[happy]` 等标签映射到具体表情组：

```yaml
emotions:
  happy:    [心心眼, 微笑]
  sad:      [哭哭眼, 泪眼]
  angry:    [生气脸]
  shy:      [脸红]
  surprised: [四周星星]
  thinking: [问号, 思考手势]
  scared:   [晕晕眼]
```

未命中走 `parse_reply()` 的关键词兜底。

### 2. actions（一次性动作映射）

把 LLM 工具调用（如 `play_animation("jump")`）映射到模型具体表情：

```yaml
actions:
  jump:   右打招呼
  eat:    右喵喵拳
  file:   画板
  spin:   转圈
  stretch: 伸懒腰
```

### 3. sleep（睡眠两段式）

```yaml
sleep:
  transition: 入睡动画名      # 一次性，播完循环 sleep_idle
  idle: 睡着循环动画名
  wake: 醒来动画名
```

### 4. watermark（是否隐藏水印）

```yaml
watermark:
  fingerprint: true           # true=按 drawable 名模糊匹配隐藏水印图层
  # 冰糖（bingtang）默认需要；超频猫猫不需要 fingerprint，关闭即可
```

### 5. random_expression（挂机随机表情池）

```yaml
random_expression:
  pool:                       # 表情池
    - 歪头
    - 打哈欠
    - 摇尾巴
    - 眨眼
  interval: [25, 70]          # 间隔秒数 [min, max]
  enable_in_chat: false       # 聊天时是否暂停
```

## cubism-sdk 三件套

`app/infra/rendering/cubism-sdk/` 下需要：

- `live2d.min.js` / `live2dcubismcore.min.js`
- `pixi.min.js`

来源：Cubism 官方 SDK 的 `Sample/Web/Demo/` 目录（或 `live2d.com/zh-CHS/sdk/download/cubism-sdk/` 申请）。**注意**：Cubism SDK 需申请，Live2D 公司对商业使用有限制，个人非商业使用通常免费。

## HTTP 服务绕过 Chromium CORS

`Live2DRenderer` 启动时会在 `127.0.0.1` 随机端口开一个 `ThreadingHTTPServer`，把模型目录挂出来。`live2d_bridge.html` 直接 `fetch('http://127.0.0.1:<port>/超频猫猫.model3.json')`，绕过 Chromium 默认的 `file://` CORS 限制。

回传 `model3.json` 时，handler 会**动态注入**两段：

```python
model3["FileReferences"]["Motions"] = {
    "idle": [{"File": "motions/idle.motion3.json"}],
    "Zzz":  [{"File": "motions/Zzz.motion3.json"}],
}
model3["FileReferences"]["Expressions"] = [
    {"Name": name, "File": f"Expressions/{name}.exp3.json"}
    for name in profile.emotion_names
]
```

原模型文件不动，桥端的 `ExpressionManager` / `MotionManager` 自动接管。

## 加载失败与恢复

- 未配置 `pet.live2d.model_dir`
- 目录不存在 / 没有 `*.model3.json`
- `PyQtWebEngine` 没装
- `Live2DRenderer` 构造抛异常

任意一条命中时进入恢复状态，保留托盘、聊天与设置入口并提示选择有效模型。修改模型目录后可重试，只有实际加载成功才进入就绪状态。连续 WebEngine 崩溃停止自动重建；不会启用帧动画，已有帧图素材仍保留。

## 自定义表情注册

渲染器扫描模型的 `*.exp3.json` 并按 profile 分类注册。`triggers.emotions` 将通用情绪名映射到表情条目，`categories` 定义分类及显示名称。

## 状态动作

在控制台进入「桌宠 → 行为 → 触发场景」，找到「AI 思考中」并点右侧「配置」。在「发型」下方的「动作（单选）」里点选「摇动金铃」，再点这组配置底部的「保存」。下次等待回复时，超频猫猫就会摇铃。其他状态也能选同一个动作，互不影响。

每个场景都可从八组动作中任选一组，也可选「跟随默认」或「不播放」。「预览效果」会临时播放当前选择，点「保存」才会写入该模型的配置。「恢复」会重置该场景的全部选项。只想恢复默认动作并保留表情、发型等设置时，选「跟随默认」再保存。睡眠、思考或拖拽期间先结束该状态再预览。

动作只影响画面。把「抱着猫枕入睡」配给提醒不会让桌宠进入休息模式，把「侧耳倾听」配给开心也不会开启麦克风。下表列出默认搭配。

| 触发条件 | 超频猫猫的默认表现 |
| --- | --- |
| 体力进入低档 | 闭眼，用猫爪手套揉眼睛 |
| 饱食进入低档 | 歪头，双手捧起空碗 |
| 购买食物成功或通用喂食结算成功 | 捧起冒着热气的猫耳杯，喝一口再放下 |
| 听到唤醒词 | 一手拢在耳边，另一手放在胸前。连续追问时不重复 |
| 心情进入高档 | 举手摇金铃，铃舌随之摆动。动作无音效 |
| 等待回复 | 翻看星图，回复开始时收书 |
| 30 分钟未互动 | 挥动挂着小鱼的逗猫棒，打个盹，下次互动时收起 |
| 托盘「桌面交互 → 陪伴模式 → 安静休息」 | 抱着猫枕闭眼呼吸，切换到其他陪伴模式后醒来。睡眠时按养成配置恢复体力 |

体力、饱食和心情沿用养成系统的分档和恢复阈值。多项同时满足时优先提示低体力，其次是饥饿，最后是好心情。状态保持不变时不会重复播放。聊天思考、朗读、拖拽和睡眠期间跳过背景提示。语音唤醒仍需单独开启。

使用默认动作时，已有手势和装扮仍然优先。明确选定动作后，冲突手势和装扮仅在播放中暂时收起。投喂优先采用单独设置的「投喂成功」，其次使用已绑定喂食的自定义动作。其他模型按可用的表情和手势匹配。

### 新绘动作素材

[分层矢量图集](../app/infra/rendering/chaopin_actions.svg)有 20 格、22 个部件。左上角起按行排列，名称和顺序对应[动作脚本](../app/infra/rendering/chaopin_actions.js)中的 `cells`。普通格为 224 × 224，第 2 格和第 8 格各有两个 112 × 224 的半格。编辑时保留每个分件的中心点。运行时直接加载该图集，无需转换或另装动作包。

- 第 2 格左边是袖身 `forearm`，右边是罗纹袖口 `cuff`。袖身随肘腕距离伸缩，袖口固定在腕点。袖身局部纵坐标 −32 处与袖口重叠，避免弯手时露缝。
- 第 8 格左边是后掌 `palm`，右边是弯指和拇指 `grip`。绘制顺序为后掌、道具、弯指和拇指。两个半格都以腕点为原点，铃柄和逗猫棒沿局部纵坐标 −22 横穿掌心，跟随手腕转动。

这套动作适配 3500 × 6000 画布的超频猫猫。在应用内按肩部、嘴和眼睛的网格定位，新绘上臂放在身体后面，前臂、手和道具放在身体前面。结束或打断时恢复原部件透明度。加载失败或模型分件不匹配时沿用原模型动作。原角色的脸、头发、身体、服装主体和物理仍由 Cubism 渲染。原模型的 `.moc3` 和 `.model3.json` 保持原样。新图层在桌宠内加载，单独用其他播放器打开模型不会出现这些动作。

换机时将整个 `desktop-pet` 文件夹复制到超频猫猫的 `.model3.json` 同级目录，重新启动桌宠和控制台。这个文件夹包含下列内容。

- `chaopin_actions.svg` 是优先加载的动作图集。缺失时程序改用内置图集。运行脚本始终随应用分发。
- `parts/` 和 `assembled/` 分别保存可编辑分件和组合示例，修改分件后需要同步到运行图集。
- `previews/<动作标识>.webp` 是素材包中的静态效果图。控制台使用文字选项，播放时直接调用桌宠渲染器。

模型资源和个人场景配置保存在本机，不随 Git 提交。

## 触发场景配置

在「触发场景」里可为每个场景选择动作，自由搭配表情、发型、配件、手势和特殊外观。场景字段 `motion` 为空时沿用旧版设置，`none` 表示停用附加动作。例如 `scenes.thinking.motion` 设为 `cheerful`，表示 AI 思考中播放摇铃动作。动作标识与名称见 [ILLUSTRATIONS](../app/infra/rendering/state_motion.py)。

- **场景清单（29 个）**
  - 聊天情绪：`chat_happy` 开心、`chat_shy` 害羞、`chat_angry` 生气、`chat_sad` 难过、`chat_surprised` 惊讶、`chat_thinking` 思考、`chat_scared` 害怕、`chat_confused` 困惑、`chat_proud` 得意
  - 状态：`thinking` AI 思考中、`sleeping` 睡觉、`wake` 醒来、`idle` 待机、`startup` 开机、`late_night` 深夜（22:00–6:00）、`idle_lonely` 许久未理（闲置 30 分钟）
  - 状态短动作包括 `low_energy` 体力不足、`hungry` 饥饿、`fed` 投喂成功、`voice_wake` 听到唤醒词、`cheerful` 心情变好。
  - 互动：`touch_head` 摸头、`touch_body` 摸身体、`double_click` 双击、`reminder` 收到提醒、`dragging` 拖拽中
  - 游戏反馈包括 `game_start` 游戏开始、`game_win` 游戏胜利、`game_lose` 游戏失败。
- 思考、睡眠和拖拽会持续到对应事件结束。聊天表情默认保持约 8 秒。状态短动作、摸头、双击和提醒会在播放结束时恢复原有外观。
- **默认值**：未自定义时从模型 YAML 的 `triggers.emotions` / `thinking` / `touch` / `actions` 推导；兼容 `surprise` / `fear` / `doubt` 等旧别名。`[love]` 使用害羞场景。模型未绑定的表情会记录日志。
- **自定义动作**：不预置固定动作，由用户在「自定义动作」卡新建（命名 + 触发方式 + 外观搭配 + 时长）。触发方式可绑定工具动作 hook（喂食 / 打开文件 / 转圈 / 伸懒腰 / 跳跃 / 游泳 / 吐舌 / 比耶）。右键面板不再提供独立动作栏。配置按模型分别持久化，不同模型的动作与外观参数独立。
- **配置文件**：`data/live2d_scenes/<模型目录名>.json`，包含场景覆盖值与自定义动作；新增场景从模型默认值推导，已有覆盖保持有效。删除该文件即恢复默认。

## 参考资料

- [live2d 官方示例](https://www.live2d.com/zh-CHS/learn/sample/)（官方免费模型）
- [模之屋](https://www.aplaybox.com/model)
- 本项目用过的[超频猫猫付费模型](https://www.bilibili.com/video/BV1uc3vzfEsN/)，注意版权
