"""显式运行时只传程序生成的测试卡，不读取任何真实窗口。"""
import base64
import io
import sys
import time
from pathlib import Path

import pytest


@pytest.mark.real_model
@pytest.mark.skipif(sys.platform != "win32", reason="Windows OCR")
@pytest.mark.parametrize("target,expected", [
    ("Search A42", {"区域": "右上", "类型": "按钮"}),
    ("放大镜图标", {"区域": "左下", "类型": "图标"}),
    ("打印机图标", {"状态": "未找到"}),
    ("单曲", {"状态": "选中", "区域": "中上"}),
    ("保存", {"状态": "禁用", "区域": "右下"}),
])
def test_synthetic_window(target, expected, monkeypatch):
    import yaml
    from PIL import Image, ImageDraw, ImageFont
    from app.agents.tools import _desktop_vision as vision, _multimodal
    from app.infra.windows_desktop import recognize_pixels
    from app.infra.desktop_plan import key, region_of

    llm = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8-sig"))["llm"]
    if not llm.get("api_key"):
        pytest.skip("未配置聊天模型")
    monkeypatch.setattr(_multimodal, "_CONFIG_PATH", None)
    monkeypatch.setattr(_multimodal, "_CONFIG", {"llm": llm, "multimodal": {"desktop_vision_use_chat": True}})
    endpoint = vision.configured_vision()
    image = Image.new("RGB", (600, 330), "white")
    draw = ImageDraw.Draw(image)
    if target in {"单曲", "保存"}:
        font = ImageFont.truetype("msyh.ttc", 23)
        draw.line((0, 76, 600, 76), fill="#cbd5e1")
        for x, label in [(46, "综合"), (251, "单曲"), (471, "专辑")]:
            draw.text((x, 29), label, font=font, fill="#135ce8" if label == "单曲" else "#475569")
        draw.rectangle((245, 72, 311, 76), fill="#135ce8")
        draw.text((42, 135), "尚未选择歌曲", font=font, fill="#475569")
        for x, label, bg, fg in [(280, "取消", "#2260df", "white"), (440, "保存", "#f1f2f4", "#b7bcc6")]:
            draw.rounded_rectangle((x, 245, x+125, 300), 8, fill=bg)
            draw.text((x+38, 256), label, font=font, fill=fg)
    else:
        draw.rounded_rectangle((410, 20, 585, 80), 10, fill="#2260df")
        draw.text((425, 35), "Search A42", font=ImageFont.truetype("arial.ttf", 26), fill="white")
        draw.ellipse((45, 236, 88, 279), outline="#182b49", width=6)
        draw.line((81, 272, 105, 296), fill="#182b49", width=7)
    output = io.BytesIO()
    image.save(output, format="PNG")
    frame = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    start = time.monotonic()
    nodes = recognize_pixels(*image.size, image.tobytes("raw", "BGRX"))
    hits = [n for n in nodes if key(n.name) == key(target)]
    local = ({"来源": "OCR", "类型": "文字", "区域": region_of(hits[0].point, *image.size)}
             if len(hits) == 1 else None)
    mid = time.monotonic()
    result = vision.locate_icon(endpoint, target, frame, lambda: False, local=local)
    print(endpoint.model, target, "OCR", local, round(mid-start, 2), "视觉", result, round(time.monotonic()-mid, 2))
    fields = result["视觉线索"]
    assert isinstance(fields, dict)
    assert expected.items() <= fields.items()
