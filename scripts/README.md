# 脚本导航

在项目根目录使用项目虚拟环境运行脚本。自动化回归入口见
[开发与测试](../docs/dev-testing.md)，日常维护脚本按用途保留在此目录。

| 用途 | 入口 | 说明 |
| --- | --- | --- |
| 启动 | `run.py`、`windows/` | 桌宠、快捷方式和本地语音服务启动 |
| 数据初始化 | `data/reset_project_data.py` | 默认仅预览；显式确认后重置，详见[初始化指南](../docs/data-reset.md) |
| 离线自检 | `verify_features.py --no-gui` | CI 门禁；默认不启动桌宠、不请求模型 |
| 工具清单对账 | `check_tool_docs.py` | 校验注册表、风险表、使用文档与技能说明 |
| 模型准备 | `prefetch_models.py` | 按参数下载本地记忆服务需要的模型 |
| 性能测量 | `measure_startup_cost.py`、`measure_live2d_cost.py`、`measure_turn_latency.py`、`measure_cache_hit.py` | 可复用的启动、渲染、调用与缓存测量；部分命令会启动进程或调用真实服务，先查看 `--help` |
| 记忆评测 | `eval_memory_recall.py` | 召回评测，使用方法见[记忆服务](../docs/memory-sidecar.md) |
| 回复录制 | `record_naturalness.py` | 显式调用模型生成评测输入；日常测试使用已有 fixtures |
| Live2D 维护 | `live2d/parse_motion3.py` | 解析指定动作文件的曲线，不修改模型 |
| 云端音色 | `voice/clone_voice.py` | MiniMax 手动克隆，显式运行会上传样本并可能计费 |
| 唱歌支持 | `rvc/` | 应用使用的音源下载、分离与变声入口 |

状态自适应决策评测保留在 `app/eval/`。测量报告、截图和运行结果写入
`tests/_artifacts/` 或本地 `docs/Develop/`，不提交。一次性验收和历史探针不作为公开脚本维护。
