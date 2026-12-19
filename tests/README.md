# 测试导航

`test_*.py` 按功能归档；参数化用例会展开为多个测试，文件数和用例数不是同一口径。
测试入口统一使用项目根目录的 `python -m pytest`，根 `conftest.py` 管理 Qt、假模型及用户数据隔离。

| 目录 | 范围 |
| --- | --- |
| `agents/`、`prompting/` | LangChain 事件流、LangGraph 项目编排、共享预算、追踪、提示词、技能 |
| `tools/` | 工具注册、参数、安全边界及 MCP |
| `memory/` | 假模型下的记忆客户端、服务端、索引与持久化 |
| `chat/`、`pet/`、`ui/`、`rendering/`、`games/` | Qt 界面、桌宠状态、渲染桥和游戏 |
| `console/`、`mail/`、`reminders/`、`voice/` | 功能接口、本地聊天 SSE 与取消 |
| `core/`、`regression/` | 公共设施与跨功能回归 |
| `integration/` | 真实模型端到端，默认跳过 |
| `browser/`、`demo/` | 离线 DOM、Live2D 桥接与网页版 demo |
| `support/`、`fixtures/` | 公共假服务、颜色计算及固定输入，不放可收集用例 |
| `_artifacts/` | 忽略的临时产物与缓存，不放测试源码或虚拟环境 |

```powershell
# 常规完整回归；不调用真实模型，数据写入临时目录
python -m pytest tests/ -q

# 修改聊天功能时，先运行相关分组；-k 可进一步筛选
python -m pytest tests/chat tests/agents -q
python -m pytest tests/mail -q -k protocol

# 显式启用耗时边界或真实模型
python -m pytest tests/ -q --run-slow
python -m pytest tests/integration -q --run-real-models

# Windows 桌面点击联调，使用当前配置的聊天模型，产生实际 API 用量
python -m pytest tests/integration/test_real_desktop_click.py -q --run-real-models

# JS 测试依赖固定版本，与历史截图目录脱钩
npm --prefix tests/browser ci
npm --prefix tests/browser test
node --test tests/demo/*.test.js
```

装好 Node.js 和 `jsdom` 后，常规 pytest 也会执行 `browser/` 的四个离线脚本；缺少依赖会明确跳过。
Python 依赖安装见 [requirements/README.md](../requirements/README.md)。

桌面点击联调会新建两个独立的 Windows 练习窗口，只把它们提供给工具，并在隔离的 Qt 确认框内选择单次允许。测试以实际按钮事件的顺序、次数和窗口状态变化作为通过条件。不会操作日常应用或加载个人聊天记录。

默认回归使用 LangChain 假模型。状态反馈验证真实工具结果、拒绝中性、冷却与去重。
旧 Agent、旧 HTTP 客户端和帧动画运行管线的专属测试已移除；Live2D 恢复与保留素材的行为继续覆盖。

新增回归应扩展对应功能文件。只有明显独立的行为才新建文件；复用辅助函数放 `support/`，
避免从另一个测试模块导入测试函数。优先验证输出、状态和几何行为，避免记录任务号、
锁定旧源码写法、逐字颜色快照，或为一次性迁移再写一套解析器。

截图与审查输出放 `_artifacts/<日期-用途>/`；用毕归档到工作区外。模型环境和开发依赖按
锁文件安装，不能把完整环境再复制进测试目录。真实语音作品、用户历史和备份由应用数据策略管理。
