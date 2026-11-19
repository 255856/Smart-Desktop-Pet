"""MiniMax 手动音色克隆；显式运行会上传样本并可能产生费用。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _load_defaults(path: Path) -> tuple[str, str]:
    import yaml

    cfg = yaml.safe_load(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    cfg = cfg or {}
    character = cfg.get("character") or {}
    llm = cfg.get("llm") or {}
    return (
        os.environ.get("MINIMAX_API_KEY") or character.get("minimax_api_key")
        or llm.get("api_key", ""),
        character.get("minimax_base_url") or "https://api.minimax.cn/v1",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--voice-id", required=True, help="自定义音色 ID，至少 8 个字符")
    parser.add_argument("--samples", nargs="+", required=True, help="参考音频文件或目录")
    parser.add_argument("--api-key", help="默认读取 MINIMAX_API_KEY 或本机配置；建议使用环境变量")
    parser.add_argument("--base-url", help="默认读取 character.minimax_base_url")
    parser.add_argument("--group-id", default="")
    args = parser.parse_args(argv)
    try:
        default_key, default_url = _load_defaults(args.config)
    except Exception:
        parser.error("无法读取配置，请检查 YAML 格式和文件权限。")
    api_key = args.api_key or default_key
    if not api_key:
        parser.error("缺少 MiniMax API Key，请设置 MINIMAX_API_KEY 或 character.minimax_api_key。")

    from app.modules.voice.minimax_tts import (
        SAMPLE_EXTS, clone_voice, collect_samples, normalize_voice_id,
    )

    paths: list[Path] = []
    for sample in args.samples:
        path = Path(sample).expanduser().resolve()
        if not path.is_dir() and not (path.is_file() and path.suffix.lower() in SAMPLE_EXTS):
            parser.error(f"无效的样本路径：{sample}（支持 wav/mp3/m4a/flac 或目录）")
        paths.extend(collect_samples(path))
    paths = list(dict.fromkeys(paths))
    if not paths:
        parser.error("指定目录中没有可用音频样本。")
    voice_id = normalize_voice_id(args.voice_id)
    print(f"将上传 {len(paths)} 段参考音频，注册音色：{voice_id}")
    try:
        clone_voice(api_key, voice_id, paths, base_url=args.base_url or default_url,
                    group_id=args.group_id)
    except Exception:
        # 服务端异常可能带鉴权或响应详情，命令行只给出排查入口。
        print("克隆失败，请检查账号权限、余额、音频要求及服务地址。", file=sys.stderr)
        return 1
    print("克隆完成，在 config.yaml 的 character 下设置：")
    print("  tts_engine: minimax")
    print(f"  minimax_voice_id: {voice_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
