"""桌宠主入口：启动 App。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

from app.core.dependencies import enable_legacy_packages

enable_legacy_packages(ROOT)

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
