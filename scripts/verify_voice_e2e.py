# -*- coding: utf-8 -*-
"""端到端：聊天窗里真对话 → 桌宠真唱 → 拿到音频文件。

走的是**应用真实链路**：真 key、真 MCP（voice server）、真 RVC、真 TTS。
只在聊天窗里发一句话，然后等语音条出现。
用法：python scripts/verify_voice_e2e.py [要唱的内容]
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from app.core.qt.qt_compat import QApplication  # noqa: E402


def main() -> int:
    qapp = QApplication.instance() or QApplication(sys.argv[:1])
    from app.core.configuration.config import load_config
    from app.agents.runtime.brain_controller import BrainController
    from app.modules.reminders.service import ReminderStore
    from app.ui.chat_window import ChatWindow
    from app.agents.runtime.langchain_config import LangChainAgentConfig

    cfg = load_config(str(ROOT / 'config.yaml'))
    print('[1/5] 启动大脑（含 MCP 桥接：语音 server 要起 RVC）…', flush=True)
    brain = BrainController(ROOT, cfg, None, ReminderStore(str(ROOT / 'data' / 'r.json')))
    print('      工具 %d 个（含 MCP %d 个）' % (
        len(brain.tool_registry.names(10) or []),
        len([n for n in (brain.tool_registry.names(10) or []) if n.startswith('mcp_')])),
        flush=True)

    # 等 MCP server 起完（voice server 要能接 mcp_voice_sing；playwright 第一次
    # 要下包，会慢一点）
    t_wait = time.time()
    while time.time() - t_wait < 90:
        names = brain.tool_registry.names(10) or []
        if any(n.startswith('mcp_voice_') for n in names):
            break
        qapp.processEvents()
        time.sleep(0.5)
    names = brain.tool_registry.names(10) or []
    print('      MCP 工具：%d 个（语音 %d 个）' % (
        len([n for n in names if n.startswith('mcp_')]),
        len([n for n in names if n.startswith('mcp_voice_')])), flush=True)

    print('[2/5] 开聊天窗…', flush=True)
    cw = ChatWindow(
        cfg.llm, cfg.character, cfg.sprite.directory,
        asr_enabled=False,
        registry=brain.tool_registry,
        context_provider=brain.chat_context,
        session_store=getattr(brain, 'session_store', None),
        memory_store=getattr(brain, 'memory', None),
        backend=cfg.brain.backend,
        langchain_cfg=LangChainAgentConfig(
            enable_checkpointer=cfg.brain.langchain.enable_checkpointer,
            checkpoint_db=str(ROOT / cfg.brain.langchain.checkpoint_db),
            max_iterations=cfg.brain.langchain.max_iterations,
            return_intermediate_steps=cfg.brain.langchain.return_intermediate_steps,
        ),
    )
    cw.resize(820, 700)
    cw.show()

    say = (sys.argv[1] if len(sys.argv) > 1
            else '唱一句「今天也要好好吃饭哦」，用大肥鱼的嗓子')
    print('[3/5] 主人说：%s' % say, flush=True)
    cw.input_edit.setPlainText(say)
    t0 = time.time()
    cw._on_send()
    print('      （等合成…最多 900 秒）', flush=True)

    deadline = time.time() + 900          # 合成是后台任务，超时上限 600s
    replied = False
    while time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.05)
        if not replied and not cw._generating:
            replied = True
            print('      桌宠已回复（%.1fs）' % (time.time() - t0), flush=True)
        if replied and not cw._voice_pending_jobs and cw._voice_arrived:
            break
    qapp.processEvents()

    print('[4/5] 检查产物…', flush=True)
    arrived = list(cw._voice_arrived)
    for m in arrived:
        print('      消息：%s' % str(getattr(m, 'content', ''))[:120], flush=True)
        for t in (getattr(m, 'tools', None) or []):
            print('      工具结果：%s' % str(t[2] if len(t) > 2 else t)[:200], flush=True)
    wavs = sorted((ROOT / 'data' / 'voice_out').glob('*.wav'),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    ok = False
    if wavs:
        w = wavs[0]
        age = time.time() - w.stat().st_mtime
        print('      音频：%s（%.1f KB，%.0f 秒前）'
              % (w.name, w.stat().st_size / 1024.0, age), flush=True)
        ok = age < 600          # 10 分钟内产出的
    print('[5/5] 结果：%s' % ('**通过** — 聊天窗里真唱出了音频' if ok else '没拿到新音频'),
          flush=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
