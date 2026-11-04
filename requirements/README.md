# 依赖环境

应用：`python -m pip install -r requirements/runtime.lock`

开发与回归：`python -m pip install -r requirements/dev.lock`

语音输入：`python -m pip install -r requirements/voice.lock`

在项目专用虚拟环境中安装。建议 `python -m venv .venv` 后使用 `.venv/Scripts/python.exe`。
`.in` 是依赖范围，`.lock` 是 uv 解析的精确版本与平台条件；重新解析：
`uv pip compile requirements/dev.in --universal --python-version 3.10 -o requirements/dev.lock --no-annotate`。
运行、开发、语音锁分别生成；切换用途时使用新环境，避免残留包影响。

运行入口与测试默认只用解释器已安装的包。旧 `.local-packages` 仅在设置
`DESKTOP_PET_LEGACY_PACKAGES=1` 时作为末位兼容来源；不会覆盖环境里的已安装包。
不修改共享 Python、现有 RVC 或 GPT-SoVITS 环境。语音模型服务继续使用其各自的解释器。

普通回归：`python -m pytest tests/`。真实模型：`python -m pytest --run-real-models`，
可同时指定单个测试文件；不应在日常 CI 中启用此选项。慢测试另用 `--run-slow`。
真实模型需要本地资产、服务或有效密钥，缺少时明确跳过；锁文件不包含模型权重。

记忆向量模型使用 `requirements/memory.in`，Agent 后端使用 `requirements/agent.in`，
开发锁已包含两者。应用最小安装没有语义模型时使用既有降级检索。
模型准备仍通过 `scripts/prefetch_models.py` 显式执行，运行中默认不下载。
