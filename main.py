"""桌宠主入口：启动 App。"""
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 加载 .local-packages — 先做关键 C 扩展探测，坏了就跳过
local_packages = ROOT / ".local-packages"
if local_packages.exists():
    _probe_ok = True
    # pydantic_core._pydantic_core 是最容易坏的 C 扩展（缺失 .pyd 文件）
    try:
        sys.path.insert(0, str(local_packages))
        import pydantic_core._pydantic_core  # noqa: F401
        sys.path.pop(0)
    except Exception:  # noqa: BLE001
        _probe_ok = False
        sys.path = [p for p in sys.path if str(local_packages) not in p]
        logging.getLogger(__name__).warning(
            ".local-packages 里的关键 C 扩展损坏（pydantic_core._pydantic_core），跳过该路径")
    if _probe_ok:
        sys.path.insert(0, str(local_packages))

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
