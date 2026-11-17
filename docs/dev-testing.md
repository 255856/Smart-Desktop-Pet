# 开发与测试

## 跑测试

先在专用虚拟环境安装 `requirements/dev.lock`；默认测试不调用真实模型。真实模型验收使用 `python -m pytest --run-real-models`，可指定测试文件，慢用例另加 `--run-slow`。

```powershell
# 全部
python -m pytest tests/ -q
python -m ruff check app memory_sidecar scripts tests

# 单独跑
python -m pytest tests/test_chat_rendering.py -v
python -m pytest tests/test_companion_log.py -v
python -m pytest tests/test_live2d_renderer.py -v
```

按域分文件：

| 文件 | 覆盖 |
|------|------|
| `test_agent_reply.py` / `test_react_loop.py` | `AgentLoop` 主循环 + 抗幻觉 3 层 |
| `test_anti_hallucination.py` / `test_hallucination.py` | 抗幻觉回归 |
| `test_reasoning_separation.py` | reasoning_delta 分离 |
| `test_backend_parity.py` / `test_langchain_agent.py` | 后端行为与计划模式 |
| `test_memory_client.py` / `test_memory_sidecar.py` | 长期记忆 |
| `test_live2d_renderer.py` | Live2D 渲染器 + SpriteRenderer 接口 |
| `test_live2d_model_profile.py` | `*.model.yaml` 解析 |
| `test_mcp.py` | MCP 协议 |
| `test_file_read_limits.py` / `test_math_safety.py` | 文件读取边界和计算安全 |
| `test_local_http_security.py` | 本地服务的 Host 和来源校验 |
| `test_agents.py` | Sub-agent 框架 |
| `test_dashboard.py` | FastAPI Dashboard |
| `test_reply_grounding_trace.py` / `test_usage_trace_wiring.py` | 工具和用量记录 |
| `test_sanitize.py` | 中文输出 + sanitize |
| `test_chat_rendering.py` | 聊天窗、TTS 同步和状态决策 |
| `test_installed_apps.py` / `test_open_tools*.py` | 应用启动工具 |
| `test_skill.py` | Skill 系统 |
| `test_state.py` | 状态管理 |
| `test_reminder.py` | 提醒 |
| `test_asr.py` | ASR |
| `test_character.py` | 情绪/标签解析 |
| `test_companion_log.py` | 决策 trace + favor 形参 |
| `test_langchain_agent.py` | LangChain 后端 |
| `test_activitywatch*.py` | ActivityWatch 集成 |

## 功能验证

```powershell
python scripts/verify_features.py
```

默认只执行离线结构与能力检查（等同 `--no-gui`），不初始化 StateManager / BrainController、不启动 sidecar，也不调用模型。报告默认写到系统临时目录 `desktop-pet-feature-check.txt`，可用 `--output PATH` 指定位置。

`--gui` 在临时目录中构造窗口并做冒烟验证；`--live` 显式探测现有 sidecar 和 Ollama 模型。这两个开关互相独立。内置 Eval 此处只检查加载与接口，不执行真实模型评测。

## CI 接入

```yaml
# .github/workflows/test.yml (示例)
- name: pytest
  run: python -m pytest tests/ -q
- name: verify_features
  run: python scripts/verify_features.py
```

`tests/test_chat_rendering.py`、`test_live2d_renderer.py` 部分用例需要 PyQt5 + 离线 `assets/`。CI 上如没图形环境，跑 `pytest --ignore=tests/test_chat_rendering.py`。

## 开发工具脚本

`tools/clone_voice.py` — MiniMax 声音克隆交互式向导（开权限后用；本项目主力走 GPT-SoVITS 离线）。

`tools/_legacy/` — 历史脚本归档（一次性截图 / 验证 / 资产生成）。生产路径别调，仅留作历史查阅。详见 `tools/_legacy/README.md`。

## 调试技巧

### 启动横幅

`python main.py` 启动横幅会显示：角色名 / 模型 / Ollama 探测结果 / 工具数 / 记忆条数 / 后端类型 / 数据文件路径。

### Crash 日志

未捕获异常会写到 `logs/crash.log`（gitignore）。最近一次崩溃栈顶是 `app/infra/rendering/motion.py:308 _step_move` 时通常是运动模块，复制给开发者。

### Trace 查看

```powershell
# 启动 dashboard
python -m app.modules.console.dashboard --port 8765
# 浏览器打开 http://127.0.0.1:8765
# 或聊天窗标题栏 Trace 按钮 / /调试 命令
```

每次 Agent 运行都会落 `data/traces.db`，可在 Dashboard 看完整链路。创新点 2 决策另落 `data/companion_log.txt`，Dashboard `/api/companion` 端点读。

### 改桌宠设置

设置在开发者控制台的「设置」Tab 里（不再有独立的 Qt 设置窗口）：
桌宠右键「控制台」/ 聊天窗顶部「控制台」/ 托盘「控制台...」都能打开。

改完点「保存全部」，桌宠立刻生效。控制台通过桌宠进程开的本地控制端口
（`app/core/pet_control.py`）驱动桌宠 —— 端口地址由主程序启动控制台时传进去
（`--pet-control-url`）。桌宠没在跑时设置改不了，页面会提示「桌宠没连上」。

### 单独跑 Live2D 真实渲染

`tools/verify_live2d.py` 已在 _legacy，新接入建议直接看 `tests/test_live2d_renderer.py` 的真实渲染段（已带 model3.json fixture）。

### 验证创新点 2 决策是否真生效

```powershell
# 1. 量化 (主人 pet_state.json 必须 feeling/food/likability 接近 0)
$env:PYTHONPATH = "E:\study\desktop-pet"
python -c "import json; from app.modules.pet.state import PetState; s = PetState(); s.feeling=0; s.strength_food=0; s.likability=0; print(s.quantize())"

# 2. 跑决策查表 (state=全 LOW + lock_screen 应当 REFUSE)
python -m pytest tests/test_companion_policy.py -v

# 3. 跑 post-LLM 拦截器 (6 个测试覆盖 preemptive 改写 + 边界)
python -m pytest tests/test_chat_rendering.py -k "v34 or v35" -v
```

## 界面回归

`tests/test_ui_followup_fixes.py` 使用 Qt 鼠标事件验证执行详情滚动、最新消息按钮和面板外部点击，并使用临时目录验证头像上传、邮件 MIME 和日志。

`node tests/live2d_tracking_smoke.cjs` 离线验证跟踪平滑，无需模型。安装开发用 jsdom 后，可运行 `node tests/mail_ui_smoke.cjs` 和 `node tests/companion_ui_smoke.cjs`。
