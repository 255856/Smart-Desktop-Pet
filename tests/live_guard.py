# -*- coding: utf-8 -*-
"""「桌宠是不是正在跑」——给几个 data/ 守卫用例用。

为什么需要：桌宠活着的时候会自己写仓库里的 data/（pet_state.json、routines.json、
voice_out/*.voicejob.json …），这时「跑完测试 data/ 一个字节都没变」这条守卫
必然是假红。与其放宽断言，不如显式跳过并说明原因。

为什么不能只看命令行绝对路径：用户/auto-start 走的是 start.bat，里面是
`cd /d %~dp0` 再 `python main.py`，所以进程命令行只有 `python main.py`，
拿不到项目路径 —— 必须再看进程的 cwd。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def live_pet_running() -> bool:
    """有没有一个「cwd 在仓库根、命令行含 main.py」的进程在跑。"""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return False
    for p in psutil.process_iter(["cmdline"]):
        try:
            cl = " ".join(p.info.get("cmdline") or [])
        except Exception:  # noqa: BLE001
            continue
        if "main.py" not in cl:
            continue
        try:
            if Path(p.cwd()).resolve() == ROOT:
                return True
        except Exception:  # noqa: BLE001
            # 读不到 cwd（权限）时保守判「活着」：宁可跳过守卫，也不制造假红
            return True
    return False
