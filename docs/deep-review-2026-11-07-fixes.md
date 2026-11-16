# 2026-11-07 深度审查修复记录

对应审查：[deep-review-2026-11-07.md](deep-review-2026-11-07.md)。修复保留了工作区已有的设置界面改动。

| 审查项 | 已实施的修复 |
| --- | --- |
| 1 音源请求私网地址 | 新增 core/public_http.py；音源与正文共用 DNS 公网校验、固定 IP、Host/SNI 和逐跳重定向校验。页面提取的候选音源也走同一入口。 |
| 2 空前缀白名单 | 显式空 prefixes 保持为空，不恢复默认前缀。 |
| 3 本地服务信任边界 | 控制服务、记忆 sidecar 和 Dashboard 启动入口统一拒绝非回环绑定。保留 Host/Origin 校验，明确本地进程属于信任范围。未新增远程服务模式。 |
| 4 响应脱敏 | 收集 YAML、settings.json 和环境中的 api_key/password/secret/token，保留跨流分块脱敏。 |
| 5 SQLite 备份 | 使用 SQLite backup API 生成一致性快照，连接显式关闭后压缩；指定文件缺失、快照或复制失败会返回失败并阻止维护操作。 |
| 6 设置保存失败 | 保存异常上报，内存恢复旧值；模型 YAML 提交后的缓存写入失败会恢复 YAML。模型 YAML 为启动真值，settings 中的模型值为启动重建的缓存。 |
| 7 并发编辑 | edit_file/multi_edit 共用规范化路径的 FileLock，锁住读取、校验、恢复副本和原子替换；显式声明 filelock 依赖。 |
| 8 邮件通知丢失 | 邮件缓存和待通知记录在同一事务写入；同步前后重试，使用固定通知 key 去重，进程重启后继续补发。 |
| 9 非对象设置 | 校验 JSON 根节点，校验备份后恢复或使用默认值；保留坏文件，后续保存前另外复制 .corrupt 文件，面板显示恢复提示。 |
| 10 非法工具参数 | 显式处理字符串、对象和 None；其余类型返回 bad_args，执行前使用 JSON Schema 校验；显式声明 jsonschema 及锁文件依赖。 |
| 11 脚本超时 | Popen 管理生命周期，Windows 使用新进程组和 taskkill /T /F，POSIX 使用独立进程会话及 killpg；超时后回收输出管道。 |
| 12 正文下载预算 | 以流读取并限制解压后的正文为 2 MiB；内容读取和全部重定向共享 15 秒预算。 |
| 13 HTTP 缓存 | 请求 Host、UA、精确超时移出缓存参数；客户端按固定超时档、代理和重定向策略缓存，最多 20 个；仅在统一关闭时释放。固定 IP 的请求禁用 cookie 传递并关闭连接，避免同 IP 不同域复用 TLS 上下文。 |
| 14 阻塞事件循环 | 运行和统计接口使用同步路由进入线程池；脱敏配置读取也移入线程池。 |
| 15 运行列表体积 | API limit 校验 1–100，recorder 同时钳制；默认列表只返回摘要。详情按事件分页，默认 200、最多 500，前端提供加载更多。内部确实需要事件时显式 include_events=True。 |
| 16 邮件搜索 | 新增 casefold 搜索列，迁移按 200 行分批回填；SQL 内筛选、计数和分页，发件摘要不读取正文。 |
| 17 本地请求资源 | 共用连接数上限 32 的服务器和请求处理器；请求头空闲超时 5 秒，正文绝对预算 10 秒；拒绝负长度、重复 Content-Length 和 Transfer-Encoding。 |
| 18 模块职责 | 运行路由提取至 web/run_routes.py，聊天 Markdown 渲染提取至 ui/chat_window/markdown.py，SettingsStore 注释改为一致性约束。保留 UI 包装入口与渲染契约；其余大型业务模块后续仍可渐进拆分。 |

验证覆盖 WAL 恢复、落盘失败回滚、跨入口并发编辑、通知失败后重启补发、旧邮件迁移、私网初始/重定向/嵌入音源拒绝、正文限量、客户端缓存、分页、事件循环、脚本派生进程超时清理和本地 HTTP 请求边界。测试使用临时数据库、合成凭据和受控本机 HTTP 服务。

最终验证：使用 E:/python3.10.10/python.exe、QT_QPA_PLATFORM=offscreen 执行 25 个相关测试模块，525 passed（84.85 秒），两个第三方弃用警告。ruff check app memory_sidecar scripts/rvc、相关 Python 模块 compileall、Dashboard 内嵌 JavaScript 的 Node vm.Script 语法检查以及 git diff --check 均通过。新增专门回归位于 tests/test_deep_review_fixes.py，邮件重试和迁移用例补充在 tests/test_mail.py。

验证边界：未收发真实邮件、调用真实模型或试听真实音源。Windows 脚本树清理采用审查建议的最低实现 taskkill；未引入 Job Object，父进程在超时前自行退出并脱离的派生进程仍需更强的作业对象机制覆盖。两份设置文件的异常回滚不等于跨文件崩溃原子事务，启动时模型仍以 YAML 为准。SQLite 在线备份会改变 -shm 中的读锁标记，业务数据库和已提交内容保持完整。
