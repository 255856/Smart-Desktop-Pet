# 界面美化与体验收口 · 设计方案（B 档）

日期：2026-11-17
范围：P0 真问题六项 + 视觉收口六组（控制台、聊天窗、桌宠本体与配套窗口）

## 背景

`docs/design/ui-redesign-2026-11-04/proposal.md` 定的「暖白陪伴手账」方向已经落地，
`implementation.md` 记录了实施结果。2026-11-17 本轮审查（真实界面走查 + 三路代码审查）
发现的问题集中在两类：

1. **真问题**：看不全、超屏、静默失败这类会挡住使用的问题；
2. **收口没做完**：颜色、按钮、焦点、图标各处各写一套，导致深色主题跟不动、
   同一控件在不同窗口长得不一样。

本方案不重开设计方向，只做两件事：**把六个真问题修掉**，**把散落的视觉规则收口到唯一真源**。

## 核心原则：唯一真源

颜色只有一处定义，Qt 与 Web 共用同一张表：

| 层 | 文件 | 职责 |
|---|---|---|
| 令牌表 | `app/core/qt/ui_theme.py` | `LIGHT` / `DARK` 两套语义色（现有 28 项，本轮补齐缺失项） |
| Web | `app/core/qt/ui_theme.py::css_variables()` | 生成 `/static/theme.css`，控制台 CSS 变量由此而来 |
| Qt | `app/ui/ui_style.py` + `app/ui/theme_manager.py` | QSS 里写令牌名 `@bubble-bg`，`translate()` 按当前主题解析成 LIGHT/DARK 的色值 |

Qt 侧的引用方式是**按令牌名**而不是按色值反查：多个令牌的浅色值相同
（如 `input-bg` / `dialog-surface` / `bubble-bg` 都是 `#FFFFFF`），若把色值写死进 QSS
再按色值反查，深色主题下会取到别的令牌的色值（实测 13 个新令牌有 3 个取错，
还会把桌宠气泡改成深底深字）。所以 QSS 写 `@token`，由 `translate()` 按名字解析；
旧的十六进制反查只作为遗留样式的兼容路径保留。

三条硬规则（改代码时按这个判）：

1. 界面里**不出现表外的颜色**：要么是令牌，要么先加进令牌表再用。
   （例外：记忆分类色、狼人杀角色色这类**标识色板**是有意的语义色，用来区分对象，
   不算 chrome，不在收口范围内。）
2. **焦点必须可见**：所有可聚焦控件有 `:focus` 规则，Tab 顺序明确。
3. **组件规格统一**：主操作 36–40px 高，图标按钮热区 ≥32px，圆角 8–10。

`translate()` 是运行时对 QSS 字符串做颜色替换（`theme_manager.py:41-50`），只认
`#hex`、不认 `rgba()`，且只映射令牌表里的值 —— 这是本轮深色主题问题的根因，
所以修法是**把颜色搬进令牌表**，而不是给 translate 打补丁。

---

## 阶段一 · P0：六个真问题

### P0-1 桌宠气泡超宽被裁

- 现状：`app/ui/pet_window.py:428-437`，气泡是桌宠窗的子控件，窗体 `setFixedSize`；
  实测 40 字气泡宽 477px、桌宠窗宽 400px（`show_bubble` 允许 60 字、流式允许 120 字）。
- 改法：气泡宽度上限 = 桌宠窗宽 − 24；`setWordWrap(True)` + `setMaximumWidth()`；
  仍放不下则按像素预算截断加省略号；尖角跟随气泡底色重绘。
- 不做独立顶层气泡窗：置顶、跟随桌宠移动、多屏边界的成本和风险都高，B 档先保证「看得全」。
- 验收：60 字气泡完整可读（允许两行），不越出桌宠窗。

### P0-2 三个小游戏窗口超屏

- 现状：狼人杀 `resize(680,920)`（`games/werewolf_window.py:312`）、五子棋 `resize(520,720)`
  （`gomoku_window.py:427`）、象棋 `resize(620,720)`（`xiangqi_window.py:720`）；
  棋盘还写死 `setFixedSize(board_px, board_px)`。1366×768 @125%（可用 614 逻辑像素高）时
  底部按钮直接看不见。
- 改法：棋盘 cell 按 `screen.availableGeometry().height()` 计算（上限 28、下限 20）；
  窗口高度 = 棋盘 + 固定 chrome，并 move 进当前屏；超小屏时给滚动兜底。
- 验收：1366×768 @125% 下三个游戏的底部按钮可见可点。

### P0-3 深色主题下的「浅底浅字」

- 现状（均不在令牌表内，深色下不替换）：
  - 记忆面板输入框聚焦底色 `#fefeff`（`app/ui/memory_panel.py:61`）
  - 狼人杀座位卡 `#fbfbff` + 文字 `#4a4a5e`（`games/werewolf_window.py:55,80-102`），
    实测对比度 ≈1.7:1
  - 控制台分页选中态白字压浅玫瑰 `--accent`（`static/dashboard.html:155`），≈2.1:1
- 改法：这些色值搬进令牌表（补 `focus-bg` / `dialog-surface` / `dialog-text` 等条目）；
  控制台选中态改 `color:var(--bg)`，与 `.btn.primary` 写法一致。
- 验收：深色模式下上述三处对比度 ≥ 4.5:1。

### P0-4 控制台顶部概览卡永远不显示

- 现状：`<div id="stats" hidden>`（`static/dashboard.html:753`）落在所有 `.view` 之外，
  `renderCards()`（`:1240`）只写 innerHTML，全文件没有任何地方 `hidden=false`
  → 整块是死代码。
- 改法：把 `#stats` 移进 `#view-runs` 内并去掉 `hidden`；CSS
  `body[data-view]:not([data-view="runs"]) .stats{display:none}` 保持（概览只在会话记录页出现）。
- **口径（2026-11-18 所有者拍板）：页面只展示前 4 张关键指标卡。**
  数据接口 `/api/overview` 仍一次返回 8 张，页面按 `.stats .stat:nth-child(n+5){display:none}`
  只显示前 4 张 —— 这是 11-04 `3720af0` 那次「运行指标不上首屏、一行四个关键指标」的有意取舍，
  保持不变。（早先此处写「8 张」是误读：规范 `proposal.md:14` 那句位于「目前影响观感和使用效率的
  主要问题」清单之下，是问题描述而非需求；同规范对会话记录页的版面描述也没有概览条。）
- 验收：会话记录页顶部出现 4 张卡，第 5~8 张不可见，其它页面不出现。

### P0-5 会话记录列表每 5 秒被拉回顶部

- 现状：`renderRunList()` 每次重绘都 `box.scrollTop=0`（`static/dashboard.html:1281`），
  配合 5 秒定时刷新（`:4063`），翻历史必被打断；收件箱版本反而保留了滚动位置
  （`static/companion.js:168`），同一应用两套行为。
- 改法：`renderRunList()` 记录并回写 `scrollTop`；只有选中项或条目数变化时才归零。
- 验收：翻到第 3 条等待 6 秒，位置不变。

### P0-6 邮件加载失败被静默吞掉

- 现状：`static/mail.js:30` 把错误写进 `#mailAccountResult`，而它在默认隐藏的
  `#mailAccountPanel` 内（`static/dashboard.html:784`）→ 邮箱已连接时错误看不见。
- 改法：账号已连接场景的错误改写到顶栏 `#mailStatus`（已有 `role="status"`）。
- 验收：同步失败时顶栏出现错误文案。

---

## 阶段二 · 视觉收口

### S1 Qt 侧颜色收口

- 令牌表补齐缺失条目（`app/core/qt/ui_theme.py`）：`focus-bg`、`dialog-surface`、
  `dialog-text`、`bubble-bg`、`bubble-text`、`overlay`、`veil`。
- 删除本地副本：记忆面板 `_MEMORY_QSS`（`memory_panel.py:46-115`）、狼人杀 `_DIALOG_CARD_QSS`
  （`games/werewolf_window.py:80-102`）、三个游戏窗口的 `#primary_btn` / `#danger_btn` 副本、
  工具解锁窗的绿/橙/紫（`chat_window/tool_unlock_dialog.py:114-121,414-416`）。
- 补全提示弹窗（`chat_window/confirm_dialog.py:53-99`）去掉 Tailwind 灰蓝与符号图标，
  改用共享皮肤与纯文字。
- 验收：全仓不再出现紫系 hex（`#a78bfa` / `#7c6cf0` / `#6d28d9` / `#c4b5fd`）与
  Tailwind 灰蓝（`#e5e7eb` / `#1f2937` / `#b91c1c`）。

### S2 Web 侧颜色收口

- 删除 `static/dashboard.html:8-25` 整块蓝色 `:root` 变量（后加载的 `/static/theme.css`
  已完全覆盖它，属于死代码），并把文件内联 CSS 中的硬编码色改 `var(--...)`：
  蓝色渐变条（`:397`）、`#b42318` / `#0a7c45` 错误成功色（`:202,:271,:461-463,:481,:487`）、
  冷灰滚动条（`:567`）。
- 失效的 `@media(max-width:1100px)` 断点块（`:569-573`）迁到 `static/companion.css`。
- 验收：控制台页面除 `theme.css` 外不再出现十六进制色值字面量。

### S3 焦点与键盘可达

- `app/ui/ui_style.py` 增加 `QPushButton:focus` / `QToolButton:focus` 描边规则；
  输入框聚焦时给 `#input_container` 加高亮边框（`setProperty("focused", True)` + QSS 选择器）。
- `setTabOrder`：输入框 → 附件 → 生成 → 语音 → 停止/发送。
- 控制台：会话筛选 chip 由 `<span>` 改 `<button aria-pressed>`；补 `#search` 的 `aria-label`；
  tablist 补 `aria-controls`、面板补 `role="tabpanel"`；顶栏未读数并入 `aria-label`。
- 验收：只用键盘 Tab 走完聊天窗与控制台，每一步都能看见焦点位置。

### S4 桌宠气泡 / 状态栏 / 快捷输入框

- 气泡底色、文字、尖角改令牌（`pet_window.py:228-232,248`）；尖角在主题切换时按当前底色重绘。
- 状态栏补数值（体力 / 饱食 / 饮水 / 心情 / 健康 / 好感 + 等级 + 金币），
  对应规范「精确值可见，不能只用文案代替」（`pet_window.py:510-548`）。
- 快捷输入框底色改令牌（`pet_window.py:639-640`），深色下不再浅底浅字。
- 验收：深浅主题下气泡与输入框文字清晰；状态栏能看到数值。

### S5 托盘菜单收敛

- `app/core/qt/tray.py:25-47`：菜单收敛为「显示桌宠 / 隐藏桌宠（互斥，按可见性切文案）、
  聊天、收件箱、控制台、高级子菜单（会话与诊断 / 管理长期记忆 / Live2D Demo）、退出」。
- 每个 QAction 设图标（优先用 `assets/icons/` 现有资源，其次 Qt 标准图标）；
  退出用危险样式，与「隐藏」明确区分。
- 验收：托盘菜单 ≤ 6 项；桌宠可见时只出现「隐藏桌宠」。

### S6 聊天用户气泡宽度

- `app/ui/chat_window/rendering.py:474-476` 的 `<table align="right" width="85%">`
  改成内容自适应（去掉 `width`，靠 `align="right"` 贴右），用户行底色与气泡底色分离：
  行透明、气泡保留玫瑰底。
- 验收：短消息气泡贴着文字宽度，不再占 85% 宽。

---

## 明确不做（YAGNI）

- 不改配色方向 —— 暖白玫瑰已定稿。
- 不把气泡改成独立顶层窗 —— 见 P0-1。
- 不做托盘图标的美术资源大工程 —— 先用现有资源与 Qt 标准图标。
- 不做消息级复制/重试/朗读、不做新会话建议项 —— 属 C 档。
- 不重做记忆网络图、不动邮箱协议层。

## 验收与回归

每一条改动配一个回归用例（新增 `tests/test_ui_polish.py`），并在每阶段结束后跑：

```bash
python -m pytest tests/ -q                 # 默认跳 slow
python -m ruff check app memory_sidecar scripts tests
python scripts/verify_features.py --no-gui
python scripts/check_tool_docs.py
python scripts/manual/verify_native_ui.py --output tests/_artifacts/ui_polish   # 真实 Qt 窗口截图
node tests/companion_ui_smoke.cjs         # 控制台 DOM 回归（需开发用 jsdom）
```

截图验收点：聊天窗浅/深/窄窗、三个游戏窗口、桌宠面板四个 Tab、提醒窗。

## 风险

- 改 QSS 会牵动所有窗口的既有快照类测试 → 每批改动后立即跑全量，失败逐条对齐。
- `translate()` 是运行时字符串替换，往令牌表加条目会影响所有窗口 → 令牌表改动单独成一批，
  先出截图对比再继续。
- 游戏窗口自适应依赖真机 DPI，offscreen 测不出 → 必须跑一次真实 DPI 验收。
- 深色对比度按色值手算，需用真实渲染复核，不以计算值代替验收。

## 拆分与提交

| 批次 | 内容 | 提交信息 |
|---|---|---|
| 1 | P0-1 ~ P0-6 | 修复界面显示与交互问题 |
| 2 | S1 Qt 侧颜色收口 + 令牌表补齐 | 统一桌面端配色与按钮样式 |
| 3 | S2 Web 侧颜色收口 + 断点修复 | 统一控制台配色与响应式断点 |
| 4 | S3 焦点与键盘 + S4 气泡状态栏 + S6 气泡宽度 | 补齐焦点态并修正气泡显示 |
| 5 | S5 托盘菜单收敛 | 精简托盘菜单并补图标 |

提交信息按项目约定：一句简短中文概括。

## 执行期补记（2026-11-17 ~ 11-18）

这份文档是开工前写的，执行期有若干口径被事实修正，记在这里。

### 用户裁决

- **P0-4 概览卡只展示前 4 张**（2026-11-18 拍板）。
  最初的「8 张」是误读：`proposal.md:14` 那句在「主要问题」清单下，是问题描述不是需求；
  真正决定口径的是 CSS 规则 `.stats .stat:nth-child(n+5){display:none}`，
  它由 `3720af0`（11-04）加入，晚于八张体系 `411ec2b`（10-29），是更晚的有意取舍。
  → 保留 4 张口径，并在规则旁写明意图注释。

### 令牌机制

- QSS 里**按令牌名**解析（`@accent`），不是按色值反查。
  原因：多个令牌的浅色值相同（`input-bg` / `dialog-surface` / `bubble-bg` 都是 `#FFFFFF`），
  按色值反查会取错令牌。旧的 hex 反查只作为遗留兼容保留。
- rgba 只在**唯一命中界面令牌**时才替换色值；命中 0 个、多个或聊天/心情色等语义色板都不换。
- 两表必须键集合一致。2026-11-18 复审后，转换顺序改为先兼容旧色值、最后解析令牌，
  因此不再要求两张表的 RGB 集合互斥，避免为了转换顺序而人为调整设计色值。
  当前已交付配色保留；回归验证每个令牌解析后等于对应主题的原值。

### 收口范围的一处补漏

S1 只列了若干窗口文件，没列 `app/ui/ui_style.py`。
实测该文件有 **115 个不同 hex、其中 98 个不在令牌表里**（旧紫家族 + Tailwind 灰蓝），
违反本文档「核心原则」第 1 条。其中：

- `CHAT_BUBBLE_CSS`（366-714 行，349 行）是**死代码**（`chat_window/__init__.py:1377`
  注明「保留作历史兼容」，全仓无引用），一个块就占 99 个 hex、84 个表外色 → 整块删除。
- `_CHAT_MD_LIGHT` / `_CHAT_MD_DARK`（565-720 行）是聊天消息排版调色板，
  走自己的 `$token` 机制；色值**原样搬进令牌表**（改名不改值 → 聊天消息外观零变化）。
- 其余 QSS 块的 hex 与 `{常量}` 回填逐个换成令牌名。

→ 这部分单开一条收尾任务，见 `docs/superpowers/plans/` 的 Task 15。

### 顺带发现的真问题（已折进后续任务）

- **头像圆圈里的字对比度不足**：`chat_window/__init__.py` 的 `_draw_avatar_char` 用 `@bg` 画字，
  而 bot 头像渐变是 `accent-lt → accent`，浅色主题下字与渐变浅端只有 **2.35:1**。
  → 渐变改成 `accent → accent-d`（两个令牌都已存在）。
- **桌宠状态栏的 chunk 色对比度不足**：四条半透明状态色压轨道只有 1.81~2.56:1。
  → 升为四个不透明令牌，实测 3.84~7.43:1。
- **控制台焦点环仍是旧蓝** `rgba(77,107,254,…)` → 换成跟主题走的颜色。
- **聊天用户气泡的主题跟随**：气泡用内联 HTML style，切主题后已渲染的消息不会重新着色
  （`chat_md_css` 重新套用只管 class 样式的 bot 气泡）。这条留给终审裁决。

