from app.web.diagnostics import startup_diagnostics


def test_first_run_reasons_and_destinations():
    result = startup_diagnostics({"model": "demo", "base_url": "https://example.com"}, {}, {})
    chat, speech, singing, memory = result["items"]
    assert chat["state"] == "unavailable" and "Key" in chat["reason"]
    assert speech["state"] == "unavailable" and speech["tab"] == "voice"
    assert singing["state"] == "unavailable" and "权重" in singing["reason"]
    assert memory["state"] == "unavailable" and memory["tab"] == "health"


def test_local_model_and_degraded_memory_are_truthful():
    items = startup_diagnostics(
        {"model": "local", "base_url": "http://127.0.0.1:11434/v1"},
        {"tts": {"up": True}},
        {"reachable": True, "degraded": True, "degradation": ["嵌入模型缺失"]},
    )["items"]
    assert items[0]["state"] == "configured"
    assert items[1]["state"] == "ready"
    assert items[3]["state"] == "degraded"
    assert "嵌入模型缺失" in items[3]["reason"]
