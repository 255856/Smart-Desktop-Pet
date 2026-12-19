"""Read-only startup readiness; configuration checks do not invoke a model."""
from urllib.parse import urlsplit


def startup_diagnostics(config: dict, voice: dict, memory: dict) -> dict:
    def item(name, state, reason, tab):
        return {"name": name, "state": state, "reason": reason, "tab": tab}

    local = urlsplit(str(config.get("base_url") or "")).hostname in {"localhost", "127.0.0.1", "::1"}
    if config.get("error"):
        chat = item("聊天", "unavailable", config["error"], "config")
    elif not config.get("model"):
        chat = item("聊天", "unavailable", "尚未选择模型，请在配置中填写模型名称。", "config")
    elif not local and not (config.get("api_key") or {}).get("valid"):
        chat = item("聊天", "unavailable", "缺少有效 API Key，请编辑配置文件或环境变量。", "config")
    else:
        chat = item("聊天", "configured", "模型配置已就绪；实际连接将在发送消息时验证。", "config")
    tts = voice.get("tts") or {}
    speech = item("朗读", "ready" if tts.get("up") else "unavailable",
                  "语音服务已连接。" if tts.get("up") else "语音服务离线，请启动本地 TTS 后重试。", "voice")
    settings = config.get("speech") or {}
    engine = settings.get("engine")
    if settings.get("service_enabled") is False:
        speech = item("朗读", "disabled", "语音服务已关闭，可在声音页启用。", "voice")
    elif settings.get("enabled") is False:
        speech = item("朗读", "disabled", "已关闭朗读，可在设置中启用。", "settings")
    elif engine == "edge":
        speech = item("朗读", "configured", "Edge 朗读已配置，合成时需要联网。", "settings")
    elif engine == "minimax":
        speech = item("朗读", "configured" if settings.get("key_configured") else "unavailable",
                      "MiniMax 朗读将在合成时验证连接。" if settings.get("key_configured") else "缺少 MiniMax 语音密钥。", "settings")
    elif engine == "gptsovits" and not settings.get("reference_exists"):
        speech = item("朗读", "unavailable", "本地参考音频缺失，请检查音色路径。", "settings")
    rvc = voice.get("rvc") or {}
    files_ok = rvc.get("runtime_files_ok", rvc.get("weight_ok") and rvc.get("python_ok"))
    singing = item("唱歌", "ready" if files_ok else "unavailable",
                   rvc.get("runtime_detail") or ("本地音色与解释器已找到。" if files_ok
                   else "缺少音色权重或语音解释器，请检查语音页的本地路径。"), "voice")
    if settings.get("service_enabled") is False:
        singing = item("唱歌", "disabled", "语音服务已关闭，可在声音页启用。", "voice")
    reasons = memory.get("degradation") or []
    reason = "；".join(str(x) for x in reasons) if reasons else "记忆索引降级，可查看健康页。"
    mem = item("记忆", "degraded" if memory.get("degraded") else "ready", reason if memory.get("degraded") else "记忆服务已连接。", "health")
    if not memory.get("reachable"):
        mem = item("记忆", "unavailable", "记忆服务离线，本轮聊天无法读取长期记忆。", "health")
    return {"items": [chat, speech, singing, mem]}
