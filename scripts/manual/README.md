# 手动验证脚本

这些脚本用假模型检查单条数据通路，适合本地查看输入和输出。在项目根目录执行，不需要真实模型 API。

## 覆盖内容

| 脚本 | 功能 | 期望看到 |
|---|---|---|
| `verify_phase2.1_vision.py` | 图片消息 | 本地图片编码和多模态请求结构 |
| `verify_phase2.2_plan_mode.py` | 2.2 Plan mode | plan() 异步生成器产出 plan-mode 指令提示,不调任何工具 |
| `verify_phase2.3_agents_md.py` | 2.3 AGENTS.md 自动加载 | cwd 下的 AGENTS.md 内容被拼到 system_prompt |
| `verify_phase2.4_sessions.py` | 2.4 SessionStore | 多次 create 后 list 看到多个 session,thread_id 唯一 |
| `verify_phase3.1_task_tool.py` | 3.1 Subagent Task 工具 | Task 工具能调起子 agent factory |
| `verify_phase3.2_skills.py` | 3.2 Skills 系统 | skills_dir 里的 .md 进 system_prompt |
| `verify_phase3.4_reasoning_effort.py` | 3.4 Reasoning effort | reasoning_effort 非空时进 payload,空时不进 |

## 怎么跑

PowerShell(Windows):
```powershell
python scripts\manual\verify_phase2.2_plan_mode.py
```

## 回归测试

日常回归使用 `python -m pytest -q`。真实模型测量使用 `scripts/measure_*.py` 的实测选项；结果存入 `tests/_artifacts/`，不要提交配置、密钥和运行日志。
