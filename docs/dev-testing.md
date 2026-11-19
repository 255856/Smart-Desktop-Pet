# 开发与测试

## 环境

在项目专用虚拟环境安装 `requirements/dev.lock`。Windows Qt 测试使用离屏平台，
公共 fixture 会设置 `QT_QPA_PLATFORM=offscreen`。浏览器 DOM 检查还需要 Node.js：

```powershell
python -m pip install -r requirements/dev.lock
npm --prefix tests/browser ci
```

目录分组、覆盖范围和新增测试约定统一见 [测试导航](../tests/README.md)，
避免在多份文档中维护重复的文件清单。参数化用例会展开为多个测试，不等于同样数量的文件。

## 回归命令

```powershell
# 默认不调用真实模型
python -m pytest tests/ -q
python -m ruff check app memory_sidecar scripts tests
python scripts/verify_features.py --no-gui
python scripts/check_tool_docs.py

# 按功能运行
python -m pytest tests/chat tests/agents -q
python -m pytest tests/mail -q -k protocol
python -m pytest tests/core/test_reset_project_data.py -q

# 显式启用慢测试或真实模型
python -m pytest tests/ -q --run-slow
python -m pytest tests/integration -q --run-real-models
```

普通测试使用假模型和临时数据；真实模型检查需要本机资源、运行服务或有效密钥，
不应默认在日常 CI 中启用。可维护的脚本入口见 [脚本导航](../scripts/README.md)；
运行性能测量或语音工具前先查看参数，确认是否会调用真实服务。

`verify_features.py` 默认执行离线检查，不启动桌宠和记忆服务；
`--gui` 在临时目录中构造界面，`--live` 探测实际服务，两者独立。
可用 `--output PATH` 指定报告位置。截图、自检输出与审查材料放在
`tests/_artifacts/` 或 `docs/Develop/`，两处均不入库。

## 调试与数据

`python main.py` 启动横幅显示当前角色、模型、后端及服务信息。
运行日志位于 `logs/`；执行追踪位于 `data/traces.db`，
养成决策日志位于 `data/companion_log.txt`，控制台可查看相关内容。

```powershell
python -m app.modules.console.dashboard --port 8766
# http://127.0.0.1:8766
```

测试必须使用临时目录，不能向真实 `data/` 写入测试消息或启动真实 sidecar。
需要重新养一只桌宠时，使用 [数据初始化脚本](data-reset.md)，先预览再显式执行。

公开文档只说明当前项目的使用、架构与维护方法；计划、审查、验收和原始测量记录
统一放本地 `docs/Develop/`。提交前至少运行完整默认回归、Ruff 和离线功能自检；
修改工具时同时完成清单对账。
