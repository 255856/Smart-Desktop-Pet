"""从本地官方压缩包安装已校验的 CPU 唤醒模型，应用启动时不联网。"""
import argparse
import hashlib
from pathlib import Path
import tarfile

SHA256 = "b2f7c89690dc8ce4c6ed6afeab7cd800c36ad1421fb6b6302b4a4b194cf7f35f"


def install(archive: Path, destination: Path):
    if archive.stat().st_size != 32654866 or hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("模型包校验失败，请使用文档中指定的完整版本。")
    names = {"tokens.txt": "tokens.txt"}
    for kind in ("encoder", "decoder", "joiner"):
        names[f"{kind}-epoch-99-avg-1-chunk-16-left-64.int8.onnx"] = f"{kind}.onnx"
    with tarfile.open(archive, "r:bz2") as tar:
        payload = {names[Path(m.name).name]: tar.extractfile(m).read()
                   for m in tar if m.isfile() and Path(m.name).name in names}
    if set(payload) != set(names.values()):
        raise ValueError("缺少模型文件。")
    destination.mkdir(exist_ok=True, parents=True)
    for name, data in payload.items():
        path = destination / name
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(f"已存在不同的文件，未覆盖 {path}")
    for name, data in payload.items():
        if not (destination / name).exists():
            (destination / name).write_bytes(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    install(args.archive, Path(__file__).resolve().parents[1] / "data" / "wake")
    print("中文唤醒模型已就绪。")
