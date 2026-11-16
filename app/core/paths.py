"""Source and packaged application paths."""
from pathlib import Path

_MARKER = "pyproject.toml"


def app_root() -> Path:
    """仓库根目录 —— 与本文件所在层级无关。

    以前靠 ``Path(__file__).resolve().parents[2]`` 定位根目录。文件一搬家
    （app/ 拆成 domain / services / adapters …）这个下标就指错地方，
    而且**常常不报错**：找不到文件时只会「配置读不到」，看着像没配而已。
    改成向上找仓库标记文件（pyproject.toml），搬到哪一层都对。
    """
    try:
        here = Path(__file__).resolve()
    except (OSError, RuntimeError):  # pragma: no cover - 极端环境
        return Path.cwd()
    for candidate in here.parents:
        if (candidate / _MARKER).is_file():
            return candidate
    return Path.cwd()
