"""离线执行浏览器行为与 Live2D 桥接回归。"""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_browser_scripts():
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node.js 执行浏览器回归")
    here = Path(__file__).parent
    dependency = subprocess.run([node, "-e", "require.resolve('jsdom')"], cwd=here, capture_output=True)
    if dependency.returncode:
        pytest.skip("先在 tests/browser 执行 npm ci 安装 jsdom")
    for script in sorted(here.glob("*_smoke.cjs")):
        result = subprocess.run([node, str(script)], cwd=here, capture_output=True, text=True,
                                encoding="utf-8", timeout=30)
        assert result.returncode == 0, f"{script.name}\n{result.stdout}\n{result.stderr}"
