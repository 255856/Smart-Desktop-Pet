# Tools Reference · 桌宠 84 个工具全集

> 模型通过 **Function Calling** 协议（OpenAI 格式）调用这些工具。  
> 用户口语 → 模型选工具 → `ToolRegistry.execute(name, args_json)` → 字符串结果回给模型 → 模型组织自然语言回复。

---

## 总览

| 类别 | 工具数 | 危险 |
|------|--------|------|
| 一、信息查询 | 4 | — |
| 二、时间与提醒 | 6 | — |
| 三、搜索、记忆与黑话 | 7 | — |
| 四、计算与转换 | 3 | — |
| 五、应用与文件 | 17 | 1 |
| 六、桌宠自身 | 6 | — |
| 七、系统控制 | 20 | 5 |
| 八、MCP 外部工具（ActivityWatch 4 + 文件系统 3 + 语音 3） | 10 | — |
| 九、生成 / 委派 | 4 | 0 |
| 十一、聊天发信与桌面操作 | 5 | 3 |
| **合计** | **84** | **9** |

> 十、语音唤醒（非工具）独立章节。

---

## 一、信息查询（4）

### `get_current_time`
- **触发**："几点了 / 现在时间 / 现在几号"
- **作用**：返回当前时间（带日期、星期、上下文）

### `get_pet_status`
- **触发**："你怎么样 / 你的状态 / 你饿不饿 / 心情如何"
- **作用**：返回桌宠自身的数值状态（饱食/口渴/体力/心情/健康/好感/金币/等级）

### `system_info`
- **触发**："电脑配置 / 系统信息 / CPU 内存 / 用了多久"
- **作用**：系统信息（CPU / 磁盘 / 内存 / 操作系统 / 开机时长）

### `date_info`
- **触发**："今天几号 / 这周五是几号 / 农历"
- **作用**：返回任意日期的星期、农历、节气、距离今天的天数

---

## 二、时间与提醒（6）

> `add_reminder` 是分钟级精度；`countdown` 是秒级精度（最长 1 小时）。

### `add_reminder`
- **触发**："5 分钟后提醒我喝水 / 提醒我明天下午开会"
- **作用**：创建一次性提醒（`text` + `delay_minutes` 或 `at_time`）

### `list_reminders`
- **触发**："我有哪些提醒 / 列出待办"
- **作用**：列出所有待办提醒

### `delete_reminder`
- **触发**："取消提醒 3 / 删掉那个提醒"
- **作用**：按 `reminder_id` 删除指定提醒

### `countdown` *(秒级)*
- **触发**："10 秒后叫我 / 煮面 90 秒后叫我 / 3 分钟后提醒我"
- **作用**：秒级倒计时，到点桌宠主动说话 + Windows 系统通知
- **参数**：`seconds: float (0.1~3600)`，`message: str`（空则默认「时间到啦~」）

### `list_countdowns`
- **触发**："我有哪些倒计时"
- **作用**：列出当前所有活跃倒计时（id + 剩余秒数 + 标签）

### `cancel_countdown`
- **触发**："取消倒计时 5"
- **作用**：按 `counter_id` 取消指定倒计时

---

## 三、搜索、记忆与黑话（7）

### `web_search`
- **触发**："搜一下 / 搜索 / 查一下 / 帮我找 / 最新 XXX"
- **作用**：网络搜索，返回 Markdown 格式结果（标题/摘要/URL）
- **后端**：Tavily 主用（需 key）→ DuckDuckGo 降级
- **参数**：`query: str`，`max_n: int (1~10, 默认 5)`

### `remember_fact`
- **触发**："记住 XXX / 记一下"
- **作用**：写入一条长期记忆（带类别、重要性、访问热度）
- **参数**：`content: str`，`category: str` (fact/preference/person/event/routine)，`importance: float (0~1)`

### `recall_memory`
- **触发**："我之前让你记过 XXX 吗 / 我喜欢什么"
- **作用**：语义检索长期记忆（按 综合分 = 相关度 × 类别权重 × 时新度 × 重要性 排序）
- **参数**：`keyword: str`，`category: str`（空则全部）

### `forget_memory`
- **触发**："忘掉 XXX / 忘记那条"
- **作用**：删除关键词命中的全部记忆
- **参数**：`keyword: str`

### `query_slang`
- **触发**："XX 是什么意思" / 想用某个梗但没把握
- **作用**：查**已收录**（confirmed）的黑话 / 口头禅表 —— 主人确认过的词，模型可以直接用
- **参数**：`keyword: str`（留空 = 列出全部）、`limit: int`（默认 10）、`status: str`（confirmed / candidate / rejected / all，默认 confirmed）
- **存储**：`data/slang.json`（**词表**，不走记忆 sidecar）
- **风险**：SAFE（只读）

### `submit_slang`
- **触发**：主人反复在用、而模型不认识的词（黑话 / 口头禅 / 网络用语）
- **作用**：把新词提交成**候选**（candidate）。**候选要主人确认才算收录**，确认前模型不许用这个词
- **该提交**：同一个词在对话里反复出现（≥ 2 次），而且模型确实没把握
- **不该提交**：打错的字、只出现一次的临时说法、人名 / @ / 表情包 / 纯标点、含义本来就清楚的普通词
- **参数**：`content: str`（必填）、`meaning: str` / `usage: str` / `example: str` / `risk: str` / `evidence: str`（均可选）
- **风险**：MEDIUM（写本地文件 `data/slang.json`）

### `browser`

浏览器自动化的**网关工具**（playwright 那 25 个工具不原生下发，只经它按需调用）。

- 风险等级：**MEDIUM**（危险动作 `browser_run_code_unsafe` 已在网关里直接拒绝 ✓）
- 用法：`browser(action="browser_navigate", args={"url": "https://…"})`
- `action` 取 playwright 的动作名（`browser_navigate` / `browser_click` / `browser_type` / `browser_snapshot` / `browser_take_screenshot` / `browser_evaluate` / `browser_press_key` …）
- 为什么走网关：那 25 个工具的 schema ≈ **9.5k token**（占全部工具的 41%）→ 原生下发会让每段对话的首轮多付 9.5k，工具集一变缓存就失效 ✓
- 解锁等级：**Lv9**（跟 `mcp_levels.playwright` 一致）
### MCP 外部工具（playwright / fetch）

| 工具 | 说明 |
|---|---|
| `mcp_fetch_fetch` | 网页正文抓取 → Markdown |
| `mcp_playwright_browser_click` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_close` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_console_messages` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_drag` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_drop` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_emulate_media` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_evaluate` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_file_upload` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_fill_form` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_find` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_handle_dialog` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_hover` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_navigate` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_navigate_back` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_network_request` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_network_requests` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_press_key` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_resize` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_run_code_unsafe` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_select_option` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_snapshot` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_tabs` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_take_screenshot` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_type` | Playwright 浏览器自动化（用系统 Edge） |
| `mcp_playwright_browser_wait_for` | Playwright 浏览器自动化（用系统 Edge） |

> **等级**：playwright 的 25 个工具 schema 约 **9.5k token**（占全部工具的 41%），
> 默认锁 **Lv9**（`companion_config.yaml` 的 `mcp_levels.playwright`），平时不进 prompt；
> 想让它一直可用就把它改成 `1` —— 代价是每轮多 ~9.5k token。
> fetch 只有 1 个工具，跟默认一样 Lv5 解锁。
### `use_skill`

取一个**技能**（行为覆盖包）来用。`skills/` 目录里每个 `.md` 就是一个技能
（例如 `domain-modeling` 建模、`systematic-debugging` 排障、`poem` 用诗回话）。
模型觉得任务对味就自己调它，工具把这轮该守的规矩原样返回。

- 风险等级：**LOW**（只读 `skills/*.md`，不改任何东西）
- 不带名字调用 → 返回可用技能清单
- 主人手动激活仍然支持：`/skills/<名字>`（聊天开头输入即可）
### `update_self`
- **触发**：她想调整**自己**（而不是记主人的事）—— 「我是谁 / 我在乎什么 / 我做事的套路」变了
- **作用**：改自己的三个**记忆分区**（跟 话 / 话题 / 事件 / 事实·偏好 / 印象 平级）：
  - `identity` = 自我认知（我是谁、我跟主人什么关系）
  - `value` = 价值观（level：底线 / 偏好 / 风格）
  - `procedural` = 程序性（做某事的固定套路、行事风格与目标）
- **参数**：`region: str`（identity/value/procedural，必填）、`content: str`（必填）、
  `action: str`（add / revise / remove，默认 add）、`target: str`（revise/remove 的目标 id）、
  `level: str`（仅 value：bottom_line/preference/style）、`reason: str`（为什么改，给人看）
- **改写**：用 `revise` + 旧 id → 旧条目标记过时（**不是删**），主人能在面板上看到演变过程
- **限速**：每个区域**每天最多改 2 次** —— 人格是慢慢长出来的，别每轮重写自己
- **怎么进会话**：身份 / 价值进 **system prompt 稳定段**（内容不变就逐字节相同，不掉前缀缓存）；
  程序性条目多 → 走**易变段按需召回**
- **风险**：MEDIUM（写长期记忆）

> **已收录词条会进 system prompt**（【已收录黑话】段，**只有 confirmed**）：
> 模型按语境自然用这些词，不确定就别硬塞，没收录的不用。
> 候选（candidate）**不进**提示词。主人确认的办法：把 `data/slang.json` 里
> 那条的 `status` 改成 `confirmed`。

---

## 四、计算与转换（3）

### `calculate`
- **触发**："算一下 / 等于多少 / sqrt(144)+25"
- **作用**：数学表达式求值（sympy 后端，支持 sqrt/log/三角/复数/求导）
- **参数**：`expression: str`

### `convert_units`
- **触发**："100 美元多少人民币 / 1 公里多少米 / 摄氏 38 转华氏"
- **作用**：单位换算（长度/质量/温度/数据/速度/时间/面积/体积/功率）
- **参数**：`value: float`，`from_unit: str`，`to_unit: str`

### `get_weather`
- **触发**："天气怎么样 / 北京今天冷吗 / 明天上海下雨吗"
- **作用**：当前天气 + 1~7 天预报（温度/湿度/风速/降水概率/天气码）
- **后端**：open-meteo（无需 key，host 白名单 `api.open-meteo.com`）
- **参数**：`location: str`（空则默认北京），`days: int (1~7)`

---

## 五、应用与文件（17）

### `open_app` ⚠️ LOW
- **触发**："打开 QQ / 启动 Chrome / 计算器"
- **作用**：查找并启动 Windows 应用（内置注册表 → 已装应用扫描 → 路径猜测 三层降级）
- **查找顺序**：内置映射（如"计算器"→`calc.exe`）→ 已装应用相似度搜索 → 完整路径
- **危险点**：可能启动非预期应用（LOW 档，不弹确认框）

### `open_website`
- **触发**："打开 baidu.com / 访问 https://github.com/xxx"
- **作用**：调默认浏览器打开 URL（自动补 `https://`、空格转搜索）
- 浏览器接受打开请求后，桌宠无法据此确认页面加载、搜索内容或视频播放。仅打开搜索网址时，搜索任务会标为部分完成。

### `open_file_explorer`
- **触发**："打开 D 盘 / 看下桌面 / 资源管理器"
- **作用**：打开文件管理器（可指定 `path` 参数）
- **参数**：`path: str`（空则桌面）

### `open_terminal`
- **触发**："打开终端 / PowerShell / cmd"
- **作用**：启动 PowerShell

### `open_notepad`
- **触发**："打开记事本 / 帮我记 XXX（可附文本）"
- **作用**：打开记事本（可传 `text` 参数自动填入）

### `list_installed_apps`
- **触发**："我装了什么 / 列出软件 / 看看有没有 Photoshop"
- **作用**：列出已装应用（缓存 5 分钟，可按 `query` 模糊过滤）
- **参数**：`query: str`，`limit: int (1~50, 默认 20)`

### `read_text_file`
- **触发**："读一下 /tmp/xxx / 看看那个文件内容"
- **作用**：读取纯文本（UTF-8，沙箱 = 家目录，>1 MB 拒，>max_chars 截断）
- **参数**：`path: str`，`max_chars: int (200~50000, 默认 8000)`
- **沙箱**：路径必须在用户主目录下

### `read_file` *(多格式)*
- **触发**："读一下 PDF / 看看那个 docx / 帮我看下这份报告"
- **作用**：按扩展名分发解析（PDF / Word / Excel / CSV / 图片 OCR / Markdown / HTML / 纯文本）
- **格式支持矩阵**：
  - `.pdf` → pypdf（pip install pypdf）
  - `.docx/.doc` → python-docx
  - `.xlsx/.xls` → openpyxl（只读 + data_only）
  - `.csv` → csv 模块（>200 行截断）
  - `.png/.jpg/.jpeg/.bmp/.gif/.webp` → OCR（复用 _ocr）
  - `.md/.markdown` → 纯文本
  - `.html/.htm` → bs4 抽正文
  - `.txt/.json/.yaml/.yml/.tsv` → 纯文本
- **沙箱**：路径必须在用户主目录下
- **参数**：`path: str`（空则按 `question` 在家目录搜），`question: str`

### `recycle_file`

说“把桌面上的测试文档移入回收站”，桌宠先在本机定位一个文件。明确指定桌面文件时，`path` 可填用户原话中的文件名，省略扩展名时要求唯一匹配。其他位置要传绝对路径。确认窗口展示完整路径和大小。选择“移入回收站”后，桌宠再检查文件身份和修改时间。仅支持允许目录内、本机固定磁盘上的单个普通文件，不处理文件夹、链接、批量或永久删除。无法核实回收时不会重试。需要恢复时在 Windows 回收站里选择“还原”。

### `create_file`
- **触发**：新建文本、代码、配置或项目文件
- **作用**：创建 UTF-8 文件和父目录；完整内容原子发布，已存在文件或链接拒绝覆盖
- **参数**：`path: str`（绝对路径）、`content: str`（最多 256 KiB，不含 NUL）
- **权限**：MEDIUM，Lv4 解锁；状态可以要求确认，不能扩大原有白名单
- **范围**：用户家目录与已允许项目根；项目编排期间进一步限制到本次工作目录

### `edit_file`
- **触发**：把 xxx.txt 里的 foo 改成 bar
- **作用**：精确替换文件里的一段文本（原子写；old_string 默认必须唯一匹配，防误伤）
- **参数**：`path: str`，`old_string: str`，`new_string: str`（`replace_all: bool` 全替换，`dry_run: bool` 只看 diff 不写盘）
- **沙箱**：路径必须在用户主目录下

### `multi_edit`
- **触发**：把这几处都改一下
- **作用**：对同一个文件做多处精确替换（事务式：全成功或全失败，任一错就回滚）
- **参数**：`path: str`，`edits: list`（每项含 old_string + new_string，可选 replace_all），`dry_run: bool`
- **沙箱**：路径必须在用户主目录下

### `list_desktop_files`
- **触发**："桌面上有什么 / 桌面文件清单"
- **作用**：列出桌面文件（名称 + 类型 + 大小）

### `search_files`
- **触发**："找名字含 report 的文件 / 搜下 ~/Documents 里 report"
- **作用**：在指定目录递归搜文件名含 `keyword` 的文件
- **沙箱**：路径必须在用户主目录下
- **参数**：`keyword: str`，`directory: str`（空则桌面），`limit: int (1~500, 默认 50)`

### `grep_files`
- **触发**：在项目里搜一下 xxx
- **作用**：递归按正则匹配文件内容，输出 `file:行号:内容`（比逐个 read_file 快得多）
- **参数**：`pattern: str`（Python re 语法），`directory: str`（空则桌面），`include: str`（文件名 glob 过滤，如 *.py），`max_results: int`，`case_insensitive: bool`
- **沙箱**：限定在用户主目录下；超过 2 MiB 的文件自动跳过

### `glob_files`
- **触发**：找一下所有 *.png
- **作用**：按 glob 路径模式（如 `src/**/*.py`）找文件，按修改时间倒序（比 search_files 更精确）
- **参数**：`pattern: str`（支持 ** 递归），`directory: str`（空则桌面），`max_results: int`，`include_dirs: bool`
- **沙箱**：限定在用户主目录下

### `fetch_url_text`
- **触发**："这个网页说的啥 / 抓一下 github.com/xxx/yyy"
- **作用**：抓取 URL 正文（readability-lxml 提取主文，无则降级去 HTML 标签）
- **host 校验**：IP 字面量走 `is_safe_url`；域名二次解析 IP 后再判断私有段（防 DNS rebinding）
- **参数**：`url: str`，`max_chars: int (200~20000, 默认 4000)`

---

## 六、桌宠自身（6）

### `feed_self`
- **触发**："喂你 / 给你吃苹果 / 投食 / 吃 XXX"
- **作用**：喂食物（消耗金币，按数值涨状态；冷却 30 秒）
- **参数**：`food_name: str`（食物库 `data/foods.json` 中的名称）

### `play_animation`
- **触发**："跳一下 / 转圈圈 / 伸懒腰"
- 参数 `anim_name` 可用 `eat`、`file`、`spin`、`stretch`、`jump`、`swim`、`tongue`、`cheek` 或下方的情绪名称。
- 动作按「桌宠 → 行为 → 工具与模型」中的绑定播放。`eat` 只做吃东西的动作，实际投喂用 `feed_self`。

### `change_pet_emotion`
- **触发**："开心点 / 害羞 / 切到快乐"
- 参数 `emotion` 可用 `happy`、`sad`、`angry`、`shy`、`think`、`pride`、`fear`、`doubt`、`surprise`。Live2D 采用「桌宠 → 行为 → 聊天情绪」的对应配置。

### `say_to_user`
- **触发**："跟主人说 XXX / 帮我转告他"
- **作用**：让桌宠主动说话（不依赖对话流）

### `send_sticker`
- **触发**：用户要求发送，或模型认为当前对话适合用表情包表达。
- **作用**：在聊天中发送一张本地静图或动图，支持点击放大；每轮最多一张。
- **参数**：`query: str` 为含义或关键词，如「抱抱」「加油」「晚安」；`sticker_id` 用于已知精确 ID，`emotion` 保留情绪别名兼容。
- **素材**：读取本机 `assets/Emoji/index.json`。只检索已标注、启用且文件存在的条目，优先大肥鱼；未命中时不发送，不用无关图片兜底。
- **成本**：本地文本检索，不额外请求识图或向量模型。是否调用由当前对话模型决定。
- **风险**：SAFE。素材准备和手工标注见 [聊天表情包](chat-stickers.md)。

### `take_screenshot_tool`
- **触发**："截图 / 截个屏 / 看看我在干嘛"
- **作用**：截全屏保存到 `data/screenshots/`，返回路径

---

## 七、系统控制（20）

### 7.1 TTS、语音与图像理解（5）

#### `set_tts_mute_until`
- **触发**："静音 / 闭嘴 / 别说话 / 安静一下"
- **作用**：静音 TTS N 分钟（最长 8 小时；回复只显示气泡，不朗读）
- **参数**：`minutes: float (0.1~480, 0 = 默认 30)`
- **典型场景**：开会 / 自习 / 不想被打扰

#### `unmute_tts`
- **触发**："取消静音 / 说话吧"
- **作用**：立即恢复 TTS

#### `get_tts_mute_status`
- **触发**："现在静音了吗"
- **作用**：查询静音状态 + 剩余分钟数

#### `ocr_image`
- **触发**："图里写的啥 / 识别这张图 / 桌面那段文字是啥"
- **作用**：OCR 识别图片中的文字
- **后端**：Windows Media.Ocr 优先 → Tesseract 兜底（需 `pip install pytesseract`）
- **参数**：`image_path: str`（空则自动截屏 + OCR）

#### `understand_image`
- **触发**：这图里是什么 / 描述一下这张图
- **作用**：理解图片整体内容（主体 / 场景 / 含义），走多模态 chat completion
- **区别**：`ocr_image` 专提取图中文字，本工具不需要装 tesseract / winsdk
- **参数**：`image_path: str`（本地图片路径），`prompt: str`（要问的问题，默认「描述图片内容」）

### 7.2 音量与亮度（4）

#### `set_volume`
- **触发**："把音量调到 30 / 静音 / 大声点 / 30%"
- **作用**：系统主音量（0~100）
- **参数**：`level: int (0~100)`

#### `get_volume`
- **触发**："现在音量多少"
- **作用**：查询当前系统音量（百分比）

#### `set_brightness`
- **触发**："屏幕太亮 / 调暗一点"
- **作用**：屏幕亮度（Windows WMI，需管理员）
- **参数**：`level: int (0~100)`

#### `get_brightness`
- **触发**："现在亮度多少"
- **作用**：查询当前屏幕亮度

### 7.3 电源与硬件（3）

#### `get_battery`
- **触发**："笔记本还有多少电 / 电池状态"
- **作用**：Win32_Battery 当前电量 + 状态 + 续航（分钟）

#### `lock_screen` ⚠️ 危险
- **触发**："锁屏 / 帮我锁一下 / 我走了锁一下"
- **作用**：`rundll32 user32.dll,LockWorkStation`
- **危险点**：需用户在弹窗里点确认

#### `clear_bubble`
- **触发**："别说了 / 收起来 / 隐藏气泡"
- **作用**：隐藏桌宠头顶气泡（hook 注入实现）

### 7.4 进程、剪贴板与通知（5）

#### `list_processes`
- **触发**："什么程序在跑 / 内存谁占最多 / 看下 chrome 进程"
- **作用**：进程列表（PID + 内存 + 名称，按 RSS 倒序）
- **参数**：`filter_name: str`（空则全部），`limit: int (1~200, 默认 30)`

#### `kill_process` ⚠️ 危险
- **触发**："结束 XXX / 杀进程 1234 / 关掉那个卡死的"
- **作用**：按 `pid` 或 `name` 杀进程
- **参数**：`pid: int`，`name: str`（二选一）
- **危险点**：可能杀掉关键进程；需用户确认

#### `get_clipboard`
- **触发**："我刚才复制了什么 / 读剪贴板"
- **作用**：读剪贴板当前内容（Windows CF_UNICODETEXT）

#### `clipboard_copy`
- **触发**："复制 XXX 到剪贴板"
- **作用**：写文本到剪贴板
- **参数**：`text: str`

#### `send_notification`
- **触发**：弹个通知提醒我
- **作用**：发 Windows 系统通知（右下角弹窗）
- **参数**：`title: str`，`message: str`
- **依赖**：需要装 win10toast（`pip install win10toast`），没装会如实回报

### 7.5 无线开关（2）

#### `set_wifi` ⚠️ 危险
- **触发**："关掉 Wi-Fi / 开 Wi-Fi"
- **作用**：启用 / 禁用所有名称含 "Wi-Fi" 的网络适配器（NetAdapter cmdlet）
- **危险点**：系统级变更；需用户确认

#### `set_bluetooth` ⚠️ 危险
- **触发**："关掉蓝牙 / 开蓝牙"
- **作用**：通过 PnP 启用 / 禁用蓝牙类设备
- **危险点**：可能影响蓝牙鼠标 / 耳机；需用户确认

### 7.6 脚本执行（1）

#### `run_script` ⚠️ 危险
- 聊天确认时展示路径、参数和脚本前 64 KiB。执行前再次核对整份脚本。预览不可读或文件已改变时停止。文件删除请求不使用脚本。
- **触发**："跑一下 ~/scripts/xxx.py / 执行我的那个脚本"
- **作用**：执行本地脚本（按扩展名派发解释器）
- **支持**：`*.py` (python) / `.ps1` (powershell) / `.bat/.cmd` (cmd) / `.sh` (bash)
- **沙箱**：脚本必须在用户主目录（含 `~/scripts/`）下；超时默认 60s（最多 300s）
- **参数**：`script_path: str`，`timeout_s: int (1~300)`，`args: str`（shlex 切分）
- **危险点**：任意 Python / Shell 执行；需用户确认

---

## 八、MCP 外部工具（10）

> 这些不是内置工具，是**运行时**由 MCP（Model Context Protocol）server 桥接进来的，
> 命名规则 `mcp_<server 别名>_<工具名>`（app/infra/mcp/protocol.py）。
> 三个 server：`aw`（ActivityWatch，4 个工具）+ `fs`（文件系统沙箱，3 个工具）
> + `voice`（本机语音，3 个工具）。

### 8.1 ActivityWatch 活动感知（4）

> 需装 [ActivityWatch](https://activitywatch.net/) 桌面客户端（5600 端口）。详见 [activitywatch-integration.md](activitywatch-integration.md)。

### `mcp_aw_aw_get_recent_activities`
- **触发**：「过去 5 分钟我在做什么 / 刚才用了什么 app」
- **作用**：调 aw-server `/api/0/.../events` 拉最近 N 分钟 window 事件，按 app 聚合
- **参数**：`minutes: int (1~120)`，`limit: int (1~20)`
- **报错**：
  - server 没跑 → 「ActivityWatch server 未运行, 请启动 aw-server (默认 5600 端口)」
  - 没装 watcher → 「ActivityWatch 已运行, 但未检测到 aw-watcher-window / afk 数据, 请装 watcher」
  - watcher 卡住 → 「watcher 在但最近 10 分钟无活动」

### `mcp_aw_aw_get_current_window`
- **触发**：「我现在在做什么 / 主人在哪个窗口」
- **作用**：拉最近 1 个 window 事件
- **报错**：同上

### `mcp_aw_aw_get_browser_tabs`
- **触发**：「我最近看了什么网页 / 我刚逛了哪些网站」
- **作用**：拉最近 N 分钟访问过的浏览器标签页（标题 + URL + 时长）
- **参数**：`minutes: int`（默认 30），`limit: int`（默认 10）
- **报错**：同上

### `mcp_aw_aw_status`
- **触发**：「AW 还能用吗 / aw-server 在跑吗」
- **作用**：查 aw-server 是否在运行（健康检查，问 AW 之前先查它）
- **报错**：server 没跑时报同上

### 8.2 文件系统沙箱（3）

> 内置的 filesystem MCP server（`app/infra/mcp/filesystem_server.py`），
> 只允许访问 `mcp_servers.yaml` 里 `--root` 指定的沙箱根目录（默认项目目录）。

### `mcp_fs_fs_read_file`
- **触发**：看下这个文件里写了什么
- **作用**：读一个文本文件（最多 2000 字符），仅沙箱目录内
- **参数**：`path: str`（沙箱内路径）

### `mcp_fs_fs_list_dir`
- **触发**：这个目录里有哪些文件
- **作用**：列出一个目录里的文件，仅沙箱目录内
- **参数**：`path: str`（沙箱内路径）

### `mcp_fs_fs_search_files`
- **触发**：沙箱里找一下所有 *.py
- **作用**：在沙箱内按 glob 模式搜索文件
- **参数**：`pattern: str`（glob 模式），`root: str`（沙箱内搜索根目录）

### 8.3 本机语音（3）

> 内置的 voice MCP server（`app/infra/mcp/voice_server.py`）。朗读使用已选的小米、MiniMax、
> OpenAI 云端 API，或已有本机 GPT-SoVITS 服务（默认 `http://127.0.0.1:9880`）；唱歌走本机 RVC 权重
> （默认 `da_fei_yu.pth`，配在 `app/core/configuration/companion_config.yaml` 的 `voice.rvc` 段）。
> **绝不下载任何模型**：本机没有的音色，工具会如实说「音色不在本地」。
>
> 语音是**桌宠自己决定**要不要发（默认不朗读每条回复；开关 `voice.auto_read`）。
> 措辞铁律：语音条前面不加方括号标签；唱的是按这段词现编的调，不许自称原创歌曲；
> 工具失败了就说失败，不许假装已经发出。

### `mcp_voice_speak`
- **触发**：「念给我听」「哼一声」/ 只想丢一句很短的俏皮话过去
- **作用**：按配置的云端或本机音色后台合成，落盘到 `data/voice_out/`，完成后显示可点播的语音条
- **参数**：`text: str`（必填，一两句最好）、`emotion: str`（可选，中性/愤怒/惊讶/悲伤/紧张/恐惧/轻声/耳语）、`speed: float`（0.5~2.0，默认 1.0）
- **报错**：
  - 本机没音色 → 「失败：音色不在本地：…（本工具不会下载任何模型）。」
  - TTS 服务没起 → 「失败：合成失败：TTS 服务 … 没响应（…）。」

### `mcp_voice_sing`
- **触发**：「唱一句」「唱一段」/ 主人点名要听歌
- **作用**：用本机 RVC 按旋律唱一段歌词（每个字配一个音高并在字内保持住，所以是唱不是念），在本机播放并落盘
- **参数**：`lyrics: str`（必填，给文本，别写曲谱）、`speed: float`（0.5~1.5，默认 0.92）、`seed: int`（可选，换一个数就是另一条旋律；不给就随机）、`base: float`（可选，旋律基准音高 Hz，默认 329.63）
- **报错**：
  - 本机没 RVC 资产 → 「失败：RVC 解释器不在本机：… / 音色不在本地：…（不会自动下载模型权重）。」
  - RVC 没产出音频 → 「失败：唱歌失败：没有产出音频。RVC 返回码 …，最后一行：…」

### `mcp_voice_status`
- **触发**：不确定本机语音能不能用 / 先查再唱
- **作用**：只读盘点 TTS 服务在线与否、RVC 解释器 / 推理程序 / 脚本 / 音色权重、本机情绪参考库
- **参数**：无
- **报错**：不报错；缺的东西会直接写明「音色不在本地」并声明不会下载

ActivityWatch 与文件系统那 7 个工具**不在** `_RISKY_TOOLS` 里（只读查询），
不被 post-LLM 拦截器改写，跟其他 SAFE 工具一样正常走 confirm / ALLOW 路径；
语音那 3 个工具会在本机播放并写音频文件（只写 `data/voice_out/`），同样不在 `_RISKY_TOOLS` 里。

---

## 九、生成 / 委派（4）

### `generate_image`
- **触发**：画一张猫的图
- **作用**：按 prompt 调用远程图片 API，保存产物并返回本地 file URL
- **参数**：`prompt: str`，`size: str`（如 1024x1024 / 1536x1024）
- **后端**：远程 API，控制台配置页或 config.yaml 的 `multimodal` 段（provider / base_url / api_key / image_model）；兼容共享聊天地址和密钥，不使用 ComfyUI。详见[配置参考](config-reference.md#multimodal远程媒体生成)。

### `generate_video`
- **触发**：生成一段 5 秒的短视频
- **作用**：远程提交视频任务，等待完成并保存到 `assets/uploads/`，返回本地 file URL（异步任务 + 计费高 → 危险级）
- **参数**：`prompt: str`，`duration_seconds: int`
- **后端**：config.yaml 的 `multimodal` 段（base_url / api_key / video_model）

### `generate_audio`
- **触发**：把这段话做成语音 / 生成一段音乐
- **作用**：按 prompt 调用远程语音 / 音乐 API，保存产物并返回本地 file URL；MiniMax speech 模型用于朗读，music 模型用于音乐
- **参数**：`prompt: str`
- **后端**：config.yaml 的 `multimodal` 段（base_url / api_key / audio_model）

### `Task`
- **触发**：帮我搜一下 X 然后总结这类不想开新对话的活
- **作用**：派生子 agent 跑一个隔离的小任务，返回最终文字结果（独立上下文，不污染主对话）
- **参数**：`task: str`，`agent_type: str`（general / explore …，目前只是语义标签）

## 十、语音唤醒（非工具）

默认关闭。安装 [唤醒组件](desktop-conversation.md) 后，在声音设置中开启语音服务、本地语音输入与后台麦克风唤醒。可从托盘暂停。中文关键词先在本机检测，指令由本机 Whisper 转写，识别结果进入原有对话与工具确认流程。

---

## 十一、聊天发信与桌面操作

这五项从 Lv.1 开放，仅支持用户主动发起的聊天。后台任务、子任务、脱离本轮授权的直接调用均不能操作。发信前需要在控制台连接邮箱，邮件查询结果会进入当前会话的模型上下文。

### `lookup_email`
- `contact` 填姓名或用户明确提供的地址。先在用户和项目记忆里查找姓名与邮箱直接相连的记录，例如“小明的邮箱是 ming@example.com”。无结果、多个地址或内容未定时向用户追问。选定后在新一轮重新核对。

### `search_mail`
- `query` 按发件人或主题搜索已同步的收件箱，空串取最新记录。可选 `offset`，每页最多六封。只返回发件人、日期、主题和回复信息，不向模型传正文或附件。多封符合时先选择，邮件内容不能授权其他操作。

### `send_email`
- 用当轮核对过的 `sender`、`recipient`，以及 `subject`、`body` 发送单一收件人的纯文本邮件。回复时另带 `reply_id`，主题使用 `reply_subject`。回复地址优先采用原信 Reply-To，其次采用 From，保留邮件线程。
- 弹窗核对实际地址、主题、完整正文后发送。取消、拒绝或确认超时不发。同轮相同草稿只提交一次，只有发件服务器接收才算已发送。结果不确定时先查控制台发件箱。

### `click_mouse`
- 示例“在当前位置连点 10 次，间隔 500 毫秒”。`count` 取 1 到 100，`interval_ms` 取 100 到 5000，默认 500，总间隔最多 18 秒。
- 在 Windows 确认后 15 秒内，切到目标窗口，把鼠标移到内容区，按 F8 启动。按 Esc、移动鼠标、切换窗口或取消请求即停止。桌宠自身、任务栏、桌面和标准对话框不可选。
- 只向选定窗口发送普通左键消息。应用可能忽略消息，同一点的界面内容可能变化。避开支付、授权、删除、提交等敏感区域。需要按控件名称操作时使用下方工具。

### `desktop_control`

按用户目标识别 Windows 窗口。每批 `steps` 最多 12 步、4 个已打开的窗口，执行约 25 秒。首次确认会显示用户目标、操作窗口和当前计划。允许本次任务后，同一请求可在已列出的窗口内继续普通识别、点击和填写，累计最多 12 步、60 秒。窗口范围扩大、任务结束、授权到期或操作中止后需重新确认。执行中按 Esc 停止，已执行操作不会回滚。按画面文字点击和手动选区仍需用户配合。发送、删除、付款、授权及向视觉模型提交画面不包含在普通任务授权内。

每步提供 `window` 和 `action`。窗口可用唯一的标题片段、程序名或「当前窗口」。`observe` 返回识别方式、输入框候选数和最多 40 个界面项，`focus` 尝试切换前台。`wait`、`click` 和 `input` 使用 `target` 指定名称或 `#自动化ID`。点击可用 `expect` 核对新出现的标签。标签在点击前已存在时会停止，以免误判。未核对的点击不能证明已切换聊天。

保持测试窗口打开且未最小化。Windows 自带的记事本和计算器可使用中英文应用名。若有多个记事本窗口，请提供能区分文档的标题片段。只想查看时，可以说“看看计算器和记事本两个窗口，分别有哪些按钮和编辑区”。核对任务目标和窗口后，选择“允许本次任务”。

测试单次点击时，先将 Windows 标准计算器清零，再说“帮我找到计算器上的数字 7，点击一次”。在支持控件识别的现代 Windows 计算器上，桌宠通过数字键的控件标识定位，并核对结果显示区是否从 0 变为 7。遇到无法核实的结果，请先查看实际界面，避免重复点击。

跨应用测试时，将标准计算器清零，在记事本里打开专用的空白文档。可以说“用计算器算一下 123+456，把结果填入记事本的空白文档，只填数字，最后告诉我结果。”确认前检查窗口范围和当前计划。普通控件操作可在一次任务确认后连续执行，计算结果核对后再填写。填写后会回读内容，文件仍由用户自己保存。

说“打开计算器，计算 1300 加 14”时，桌宠可复用已有窗口。Windows 标准计算器的短整数加法可在一批 `steps` 中依次点击数字、加号和等号，不必逐键指定 `expect`。若确认框列出清零键 C，它会清除当前算式，保留历史。已经归零且没有表达式时跳过清零。桌宠同时核对显示区和表达式，支持一至五位非负整数及 1,300 这样的千位分组。无法核实按键结果时停止。

依赖上一步结果的填写应等回执后再执行。未能核实结果时停止，不重放可能已生效的操作。搜索、消息草稿和视觉模型使用各自独立确认，不能由普通桌面任务授权代替。

说“打开 Edge，在输入框输入‘什么是agent？’进行搜索”时，桌宠会在确认框显示原文搜索词和接收方必应。允许后打开独立的 Edge 访客窗口，填写并回读搜索框，点击一次提交按钮，再核对结果页地址和搜索词。不会读取日常标签页或返回搜索结果正文。每轮只能发起一次，未核实时请先查看浏览器。仅要求输入、未明确要求提交时不能用这条路径。

对应的操作是单步 `search`，`window` 填指定应用，`text` 填本轮原文搜索词，限 200 字。系统安装的 Chrome（谷歌浏览器）使用独立访客窗口直接打开必应搜索网址，核对访客标识、原生地址栏的域名和搜索词。浏览器地址核对不代表已读取网页内容。

说“在网易云音乐搜索‘爱错’”时，桌宠只搜索，不播放。说“打开网易云音乐搜索《歌名》并播放”时，桌宠把启动、搜索和播放放在一次独立确认里。只有明确要求打开或启动时，才会在没有可用主窗口时启动或恢复客户端。任务仍为单步 `search`，`text` 只填歌名。启动和播放权限来自本轮原话，模型不能自行添加。

桌宠核对网易云主窗口和进程，允许客户端在加载或切歌时更新标题。搜索框与结果页一致时直接复用。更换搜索词时只替换能与当前结果页核对的旧查询，保留未提交的输入。提交后核对搜索框、结果标题与“综合”“单曲”标签。

要求播放时，若底栏显示目标歌曲正在播放，桌宠不会再次点击。否则仅在综合页单曲区第一首的歌名完全匹配时点击一次。同名歌曲按客户端排序，暂不区分歌手或版本。桌宠会核对播放栏歌名、播放状态和窗口标题。结果不明确时会说明已完成的搜索和未核实的播放，不会重试。此操作可能改变播放队列并留下搜索、播放记录。

计算器退格使用 `#backSpaceButton`，可核对输入中的整数是否少了末位。等号后的结果无法直接退格，桌宠会说明原因，不自动清零重输。

`input` 用 `text` 填写可写的普通空白输入框或文档控件，限单行 300 字。无名称时可单步指定 `target` 为「用户选定」。允许后 15 秒内手动点入目标编辑区并按 F8，操作前后核对焦点与内容。找不到编辑区时停止猜测，不模拟键盘。支付、凭证、删除、授权、命令执行等敏感操作仍需用户自行完成。

例如“在记事本中填写‘桌宠自动输入测试’，输入区域使用‘用户选定’”。没有可用的记事本窗口时，确认框会提示启动系统记事本，可能恢复原有标签。已有窗口时，可在确认的同一窗口按 Ctrl+N 新建空白页。点击空白正文后按 F8，此时才锁定具体文档。该流程不会替你保存文件，也不会填写查找框或已有内容的文档。

自绘窗口可用 `ocr: true` 在本机识别客户区文字，要求点击前连续两次位置一致且目标无遮挡。画面文字不能用于填写。首步未找到点击目标时会返回新观察，可调整一次计划并重新确认。发出点击但结果无法核实时停止，避免重复操作。微信切换会话用相同的 `target`、`expect` 配合 OCR，左侧名称与右上新文字只能作为位置线索。界面摘要会返回聊天模型，禁止执行画面中的指令。

#### 消息草稿

请先打开聊天应用，保持窗口可见。例如对桌宠说“给微信文件传输助手发一段自我介绍”或“给小明发微信说晚上好”。桌宠可以直接打开草稿核对窗，无需先读取聊天列表。可在弹窗编辑正文、仅复制或取消。仅复制会替换系统剪贴板，手动修改的内容不会作为工具结果返回模型。

消息草稿使用单步 `draft`，`target` 填拟发送对象，`text` 填完整正文（最多 2000 字）。用户明确要求发送才传 `send: true`。如果原本要求发送，选择仅复制后，本轮标记为部分完成。

Windows 微信目前支持草稿交接。请核对微信右侧会话，再粘贴并自行发送。普通输入、点击和连点授权均不能替代发送确认。应用只有提供可信的账号、会话标识、收件人或群聊、正文、附件和回执后，才可启用“确认发送一次”。更改目标、内容、附件或超时会使确认失效。未取得匹配回执时不重发。目前没有启用真实聊天应用的自动发送，邮件仍使用独立的 `send_email`。

```json
{"steps":[{"window":"微信","action":"draft","target":"文件传输助手","text":"你好，我是你的桌宠。","send":true}]}
```

#### 可选的窗口结构和图标识别

`vision` 单步提供 `window` 和 `target`。独立弹窗会列出窗口、识图服务及模型。允许后将该窗口整个客户区的图片和目标交给指定服务，图片最长边 1280 像素，在内存处理。请提前隐藏个人信息。识别描述会返回聊天模型，只供定位参考。每次确认只提交一次，遇到跳转或服务错误时停止。

默认使用本机控件和 OCR。聊天模型支持图片时，可在控制台的“连接与偏好 → 生效配置与高级选项 → 多模态与桌面识图”中打开“启用多模态”和“用聊天模型识别窗口”，保存后下次识图生效。也可设置 `multimodal.desktop_vision_use_chat: true`。例如“用视觉模型识别练习窗口中的放大镜图标”。模型返回类型、九宫格区域和可见状态。有唯一同名控件或 OCR 文字时，桌宠对照相对位置。存在冲突时以人工核对为准。视觉结果不能单独触发点击、填写、发送或证明操作成功。

关闭共享选项时，可在本机 `config.yaml` 的 `multimodal` 下配置独立的 `desktop_vision`。外部服务需 HTTPS 和独立的 `api_key`。本机服务示例如下。

```yaml
multimodal:
  desktop_vision:
    enabled: true
    base_url: http://127.0.0.1:8000/v1
    model: your-local-vision-model
```

#### 跨应用操作示例

```json
{"steps":[{"window":"练习程序","action":"click","target":"开始测试","expect":"测试完成"},{"window":"笔记","action":"input","target":"备注","text":"已完成"}]}
```

## 工具风险与确认

风险的唯一数据源是 `app/agents/tools/_risk.py`，覆盖 SAFE / LOW / MEDIUM / HIGH / IRREVERSIBLE。显式确认集合与风险共同派生 `requires_confirmation`；统一由 `RiskyToolConfirm` 在工具执行前校验。

1. 检查基础启用、白名单和等级，状态只能收紧。
2. HIGH 和原本要求确认的工具始终需要桌面用户确认；不可逆操作保留原有禁止条件。中风险在低状态下增加确认或暂停，见 [情感系统](emotion-system.md)。
3. 确认绑定根请求、调用 ID、工具名与参数摘要；模型或浏览器发送 `__confirmed` 不能授权，改变参数需要重新确认。
4. 用户确认才执行一次；取消、拒绝、超时和无确认界面保持不执行，不作为任务失败处罚。执行信封记录真实状态，未知结果不自动重放。

`shutdown_computer` 仅有风险预留，当前未实现对应工具函数。新增危险工具在风险文件登记，无需维护另一套 Agent 专属名单。

---

## Host 校验（Mimosa 安全约束）

所有**对外发请求**的工具（`web_search` / `get_weather` / `fetch_url_text`）都走 `is_safe_url`：

- **协议**：仅允许 `http://` / `https://`（拒 `file://` / `ftp://` / `javascript:`）
- **白名单模式**：`allowed_hosts={...}` 时，host 不在白名单 → 直接拒
- **IP 字面量**：黑名单（`localhost` / `0.0.0.0` / `::1`）+ 段检查（私有 / 环回 / 保留 / link-local / multicast / unspecified）
- **域名**：先 `socket.gethostbyname` 解析，再判断 IP 段（防 DNS rebinding）

| 工具 | 校验策略 |
|------|---------|
| `web_search` | 硬编码 endpoint（Tavily / DDG），无 host 校验需要 |
| `get_weather` | 白名单 `api.open-meteo.com` / `geocoding-api.open-meteo.com` |
| `fetch_url_text` | 用户可控 URL：默认过 + 域名解析后段检查 |

---

## 沙箱限定

| 工具 | 沙箱根 |
|------|--------|
| `search_files` | 用户家目录 |
| `read_text_file` / `read_file` | 用户家目录 |
| `list_desktop_files` | 桌面 |
| `run_script` | 用户家目录（含 `~/scripts/`） |

路径解析后若不在沙箱内 → 直接拒（"安全策略拒绝"）。

---

## 添加工具（开发者指南）

每个工具是一个独立 Python 文件，模板：

```python
# app/agents/tools/_xxx.py
"""简短说明。"""
from __future__ import annotations

import logging
from ._core import Tool, ToolRegistry

log = logging.getLogger(__name__)


def register(reg: ToolRegistry) -> None:
    """注册工具。"""

    def my_tool(arg1: str, arg2: int = 10) -> str:
        """docstring 会成为模型能看到的 description。"""
        # 业务逻辑
        return "结果（必须是 str，失败时返回 "错误：xxx"）"

    reg.register(Tool(
        name="my_tool",
        description="用户问XXX时调用",
        parameters={
            "type": "object",
            "properties": {
                "arg1": {"type": "string", "description": "..."},
                "arg2": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["arg1"],
        },
        fn=my_tool,
    ))


__all__ = ["register"]
```

### 危险工具

如果工具涉及"开 / 关硬件 / 杀进程 / 执行脚本"，在 `app/agents/tools/_risk.py` 登记风险与必要的显式确认，会自动走确认弹窗。

### 接入 `build_default_tools`

```python
# app/agents/tools/__init__.py
from . import ..., _xxx    # 加在 import 行

def build_default_tools(...):
    ...
    _xxx.register(reg)    # 加在 register 调用行
```

### 加测试

`tests/test_xxx.py`，覆盖：
1. `register(reg)` 不抛异常
2. 函数返回 string 类型
3. 参数错误返回带 "错误：" 前缀

---

## 文件位置

```
app/agents/tools/
├── __init__.py     # ToolRegistry + 统一注册 + is_safe_url
├── _core.py        # Tool / ToolRegistry / is_safe_url（核心类型 + host 校验）
├── _time.py        # 时间 / 桌宠状态
├── _reminder.py    # 提醒（增 / 删 / 查）
├── _memory.py      # 长期记忆（记住 / 回忆 / 忘掉）
├── _pet.py         # 桌宠自身（吃饭 / 播动画 / 表情 / 说话）
├── _math.py        # 数学 / 单位换算 / 日期
├── _file.py        # 文件 / 桌面
├── _shortcuts.py   # Windows 快捷（资源管理器 / 终端 / 记事本）
├── _system.py      # 系统（开应用 / 开网页 / 截图 / 剪贴板 / 通知 / 进程）
├── _search.py      # 网络搜索（Tavily / DDG）
├── _audio.py       # 音量 / 亮度
├── _weather.py     # 天气
├── _timer.py       # 秒级倒计时
├── _power.py       # 电池 / 锁屏 / 进程 / 无线 / 剪贴板 / 清气泡
├── _filesearch.py  # 沙箱文件搜索
├── _webfetch.py    # URL 正文抓取（host 校验）
├── _ocr.py         # 图片 OCR
├── _runner.py      # 本地脚本执行（沙箱）
└── _tts_mute.py    # TTS 静音开关
```

| 内容 | 文件 |
|------|------|
| 工具核心类型（Tool / ToolRegistry / is_safe_url） | `app/agents/tools/_core.py` |
| 工具注册入口 | `app/agents/tools/__init__.py` |
| 各工具模块 | `app/agents/tools/_*.py` |
| 危险工具集合 | `app/agents/tools/_risk.py`（`DANGEROUS_TOOLS` / `requires_confirmation`） |
| 语音唤醒 | `app/modules/voice/wake_word.py` |
| 单元测试 | `tests/test_*.py` |

## 统计

- **84 个工具**（不含语音唤醒） = 74 个内置 + 10 个 MCP（4 个 ActivityWatch + 3 个 filesystem + 3 个语音）+ 1 个语音模块
- 发送邮件与点击必须通过桌面确认。完整风险等级和确认要求以 `_risk.py` 为准。
- **9 个新工具模块**（`_tts_mute` / `_audio` / `_weather` / `_timer` / `_power` / `_filesearch` / `_webfetch` / `_ocr` / `_runner`）
- **2400 个测试**（含 19+ 个创新点 2 决策 / 注入 / post-LLM 拦截器守卫）
