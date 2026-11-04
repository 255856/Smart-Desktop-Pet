"""Source and packaged application paths."""
from pathlib import Path


def app_root() -> Path:
    try:
        return Path(__file__).resolve().parents[2]
    except (OSError, RuntimeError, IndexError):
        return Path.cwd()
