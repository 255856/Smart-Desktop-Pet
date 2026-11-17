"""逐个 import app/ 下的每个模块 —— 搬家改造期间最怕「绿灯下悄悄坏了」。

pytest 只收集**被测试引用过**的模块（约 121 个），app/ 里剩下的几十个
（app/core/network/local_http.py、app/infra/mcp/activitywatch_server.py 这些）
一次都没被 import 过 —— 目录搬家时它们断掉，测试照样全绿，
要等真跑起来才炸。这个用例把 app/ 全扫一遍，缺哪块自己喊出来。

在子进程里跑：导入有副作用（Qt、SQLite 连接、目录创建），
别污染测试进程本身。
"""
from __future__ import annotations

import os
import pkgutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"

_SWEEP = r"""
import importlib, sys
from pathlib import Path
_root = Path({root!r})
sys.path.insert(0, str(_root))
from app.core.dependencies import enable_legacy_packages
enable_legacy_packages(_root)
failures = []
for name in {names!r}:
    try:
        importlib.import_module(name)
    except BaseException as exc:
        failures.append((name, "%s: %s" % (type(exc).__name__, exc)))
for name, err in failures:
    print("IMPORT-FAIL", name, err)
print("SWEEP total=%d failed=%d" % (len({names!r}), len(failures)))
sys.exit(1 if failures else 0)
"""


def _module_names() -> list[str]:
    return sorted(info.name for info in pkgutil.walk_packages([str(APP)], prefix="app."))


def test_every_app_module_imports():
    names = _module_names()
    assert len(names) > 100, f"只扫到 {len(names)} 个模块，扫描本身有问题"

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["PYTHONIOENCODING"] = "utf-8"
    script = _SWEEP.format(root=str(ROOT), names=names)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True, timeout=900, env=env, cwd=str(ROOT),
    )
    output = (result.stdout or "") + (result.stderr or "")
    assert result.returncode == 0, output
    assert "SWEEP total=%d failed=0" % len(names) in output, output
