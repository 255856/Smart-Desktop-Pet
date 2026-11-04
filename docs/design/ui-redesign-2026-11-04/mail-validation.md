# 邮箱与原生界面验证

本轮新增 IMAP 收件、SMTP 发送和回复、邮件通知与下载附件，并补做 Windows 原生窗口交互验证。记忆模块的网络图保留。

## 已执行

- 邮箱与界面相关 Python 回归：236 项通过；修复失败动画后追加运行聊天预算、超时、显示与界面回归，71 项通过。两组存在交集，不累加为独立用例数。
- 邮箱前端 DOM 验证：连接表单、授权码清空、只登录不发信、正文转义、附件入口、已读保存失败、Reply-To、草稿保留、重复点击、发送期间编辑、第二封邮件、明确失败、结果未知、请求中断和断开连接。
- 原控制台 DOM 验证：导航、分区保存、设置草稿、记忆网络图／列表切换、搜索、通知处理和主题同步。DOM 验证不等同真实浏览器验收。
- 本机 TLS IMAP/SMTP 服务：使用临时 CA 并保持证书验证，实际标准库连接、登录、只读收件、摘要和正文获取、附件、回复头、幂等发送、STARTTLS，以及不可信证书拒绝。邮件只进入本机测试服务。
- QQ、163 实网检查：`imap.qq.com:993`、`smtp.qq.com:465`、`imap.163.com:993`、`smtp.163.com:465` 均完成证书验证和协议握手，没有提交凭据或发送邮件。
- Windows 原生交互：实际 `windows` Qt 平台，通过 Windows 鼠标键盘操作独立测试窗口。覆盖输入与离线发送恢复、历史搜索、Esc、草稿、更多菜单清屏、520×420 和 760×640、浅深主题、标题栏拖动、真实精灵桌宠右键、面板四分类、签到禁用状态、消息与游戏信号、屏幕边界、提醒延后五分钟和完成信号。

原生验收使用实际 ChatWindow、PetWindow、PetPanel 和 AlarmWindow，数据目录与 QSettings 独立。提醒只检查按钮和信号，未触发真实系统计划任务；游戏只检查启动信号。未启动 ASR 或外部模型。桌面检查为自动化原生交互及截图复核，没有记作完整人工手测。

验证发现并修复两个界面问题：精灵窗口缺少视线计时器初始化，显示时导致进程退出；聊天请求失败后流式锚点残留，等待动画会在清屏后继续重画旧内容。

## 复现入口

```powershell
$env:QT_QPA_PLATFORM='offscreen'
python -m pytest tests/test_mail.py tests/test_mail_protocol.py tests/test_pet_visibility.py tests/test_chat_failed_animation.py tests/test_ui_redesign.py -q
```

协议测试需要 `cryptography` 生成一次性本机证书，缺少依赖时会明确跳过。邮箱授权码测试需要 Windows DPAPI。

```powershell
# 安装 jsdom 到测试依赖目录后，将该目录设为 NODE_PATH。
node tests/mail_ui_smoke.cjs
```

```powershell
# Windows 交互式桌面，需要 PyQt5、pywinauto 和 Pillow。
# 脚本会将自己的测试窗口置顶、执行输入，结束时关闭窗口并恢复原前台窗口。
python scripts/manual/verify_native_ui.py
```

原生截图、进程日志和结果位于本地 `tests/_artifacts/mail_native_20261104/`，该目录不入库。输出 `result.json` 记录交互结果；脚本也检查子进程正常退出。

截图复核：

![原生窄聊天窗与深色主题](native-chat-dark.png)

![原生桌宠消息分类](native-pet-messages.png)

![原生提醒窗](native-alarm.png)

## 未完成范围

真实浏览器连接返回 `Browser use requires a trusted Node REPL browser service`。Browser 技能要求“Only the Node REPL `js` tool (`mcp__node_repl__js`) can be used to control the selected browser”，因此没有改用独立 Playwright 或 QtWebEngine 绕过。真实浏览器中的视觉布局、WebGL/GPU、邮箱页面点击和下载仍待可用连接恢复后验收。

真实 QQ／163 账户认证及外部邮件投递没有执行，等待用户在本机设置授权码。Live2D 动作、跨显示器、读屏和完整人工长时间使用未覆盖。上述项目没有被 DOM 或离屏渲染结果替代。
