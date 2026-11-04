"""Legacy local packages are an explicit fallback, never an import override."""
import os
from pathlib import Path
import sys


def enable_legacy_packages(root: Path) -> bool:
    path = root / ".local-packages"
    if os.environ.get("DESKTOP_PET_LEGACY_PACKAGES") != "1" or not path.is_dir():
        return False
    if str(path) not in sys.path:
        sys.path.append(str(path))
    return True
