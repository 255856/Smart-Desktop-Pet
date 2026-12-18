# -*- coding: utf-8 -*-
"""长期记忆管理面板单元测试：增删 / 去重 / 搜索 / 类别筛选 / 信号 / ChatWindow 接入。

后端是 **记忆 sidecar 的 HTTP 客户端**（进程内的老记忆库已经删掉了）：
这里用 tests/support/fake_sidecar.py 的假实现顶替网络，不要求真 sidecar。
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core.qt.qt_compat import QApplication  # noqa: E402
app = QApplication.instance() or QApplication(sys.argv)

from app.agents.memory.memory_client import (  # noqa: E402
    CATEGORY_TO_KIND, MemoryClient, category_to_kind,
)
from app.core.configuration.config import CharacterConfig  # noqa: E402
from app.ui.chat_window import ChatWindow  # noqa: E402
from app.ui.memory_panel import MemoryDialog, CATEGORY_LABELS  # noqa: E402
from tests.support.fake_sidecar import install  # noqa: E402


def _store():
    """一个装了假 sidecar 的客户端，预置 3 条记忆。"""
    client = MemoryClient(cooldown=0.0)
    fake = install(client)
    for text, cat, imp in (
        ("主人不喜欢吃香菜", "preference", 0.9),
        ("主人是大三学生", "fact", 0.5),
        ("主人的室友叫阿杰", "person", 0.6),
    ):
        client.add(text, kind=category_to_kind(cat), importance=imp, category=cat)
    # 更新时间拉开，保证「按时间倒序」可断言
    for n, card in enumerate(sorted(fake.cards.values(), key=lambda c: c["text"])):
        card["updatedAt"] = 1000 + n
    return client


def test_dialog_add():
    m = _store()
    dlg = MemoryDialog(m)
    n = m.count()
    dlg.new_edit.setText("主人每周五晚上打球")
    dlg.new_cat.setCurrentIndex(dlg.new_cat.findData("event"))
    dlg._on_add()
    assert m.count() == n + 1
    assert any("打球" in i.content and i.category == "event" for i in m.all())
    # 新增后输入框清空
    assert dlg.new_edit.text() == ""


def test_dialog_add_duplicate_keeps_count():
    m = _store()
    dlg = MemoryDialog(m)
    n = m.count()
    # 面板默认类别是「事实」，预置里的「主人是大三学生」也是 fact
    dlg.new_edit.setText("主人是大三学生")
    dlg._on_add()
    # 内容派生的卡片 id → 同一类别里同一条事实写两次是幂等的
    assert m.count() == n
    assert "主人是大三学生" in dlg.change_feedback.text()


def test_dialog_delete():
    m = _store()
    dlg = MemoryDialog(m)
    items = m.all()
    n = len(items)
    dlg._on_delete(items[0].id)
    assert len(m.all()) == n - 1


def test_dialog_search_filter():
    m = _store()
    dlg = MemoryDialog(m)
    dlg.search_edit.setText("香菜")
    filtered = dlg._filtered_items()
    assert len(filtered) == 1
    assert "香菜" in filtered[0].content


def test_dialog_category_filter():
    m = _store()
    dlg = MemoryDialog(m)
    dlg.cat_combo.setCurrentIndex(dlg.cat_combo.findData("person"))
    filtered = dlg._filtered_items()
    assert [i.content for i in filtered] == ["主人的室友叫阿杰"]


def test_dialog_changed_signal():
    m = _store()
    dlg = MemoryDialog(m)
    seen = []
    dlg.changed.connect(lambda: seen.append(1))
    dlg.new_edit.setText("主人喜欢在雨天散步")
    dlg._on_add()
    assert seen


def test_chat_window_uses_client():
    m = _store()
    char_cfg = CharacterConfig(name="小汐")
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    cw = ChatWindow(llm_cfg, char_cfg, 
                    asr_enabled=False, memory_store=m)
    assert cw.memory_store is m
    assert hasattr(cw, "btn_memory")
    import time
    cw.show()
    cw._details_action.setChecked(True)
    deadline = time.monotonic() + 2
    expected = f"{m.count()} 记忆"
    while expected not in cw._details_label.text() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert expected in cw._details_label.text()
    # 打开面板
    cw._open_memory()
    assert cw._memory_dlg is not None
    # 再次打开应复用同一实例
    first = cw._memory_dlg
    cw._open_memory()
    assert cw._memory_dlg is first
    cw._memory_dlg.close()
    cw.close()


def test_chat_window_without_memory_store():
    char_cfg = CharacterConfig(name="小汐")
    llm_cfg = type("L", (), {"model": "test", "api_key": "test"})()
    cw = ChatWindow(llm_cfg, char_cfg, 
                    asr_enabled=False, memory_store=None)
    assert cw.memory_store is None
    # 无存储时不应崩溃（追加系统提示）
    cw._open_memory()
    assert cw._memory_dlg is None


def test_category_labels_cover_all():
    """面板的类别标签要覆盖客户端认的全部类别（否则有的卡筛不出来）。"""
    assert set(CATEGORY_LABELS.keys()) == set(CATEGORY_TO_KIND.keys())


def test_category_is_recovered_when_list_strips_it(monkeypatch):
    """真 sidecar 的 /list 只回固定字段（不含写卡时塞的 category）。

    面板要按「偏好 / 共同经历」这类老类别筛选，就得从 sidecar 的真值文件
    cards.json 里按 id 补回来 —— 这条钉住那个补齐逻辑。
    """
    client = MemoryClient(cooldown=0.0)
    fake = install(client)
    client.add("一起下棋你输了", kind=category_to_kind("shared"),
               importance=0.7, category="shared")
    cid = next(iter(fake.cards))
    fake.cards[cid].pop("category")            # 模拟 _public_card 的字段投影
    monkeypatch.setattr(client, "_cards_from_file",
                        lambda: [{"id": cid, "category": "shared"}])

    items = client.all()
    assert items and items[0].category == "shared"
    assert [v.content for v in client.recent_shared(3)] == ["一起下棋你输了"]

    # 不要求类别时不读文件（proactive 的 recent() 不该多一次 IO）
    called = []
    monkeypatch.setattr(client, "_cards_from_file",
                        lambda: called.append(1) or [])
    fake.cards[cid].pop("category", None)
    client.recent(1)
    assert called == []


def test_panel_lists_cards_from_sidecar():
    """面板的「全部」列表来自 sidecar（/list），不是本地记忆库。"""
    m = _store()
    fake = getattr(m._http, "__self__", None)
    items = m.all()
    assert len(items) == 3
    assert all(i.id and i.content for i in items)
    # 更新时间倒序
    assert items[0].updated_at >= items[-1].updated_at
    assert fake is not None, "必须真的问过假 sidecar 的 /list"
    assert fake.count("/list") >= 1


def test_edit_preserves_metadata_and_rejects_stale_write(tmp_path):
    from memory_sidecar.store import MemoryStore
    store = MemoryStore(data_dir=tmp_path, use_vector=False, use_rerank=False, use_bm25=False)
    store.upsert([{"text": "红茶", "id": "tea", "source": "chat", "hitCount": 5, "arousal": .4}])
    assert store.edit_text("tea", "红茶", "白茶")
    assert not store.edit_text("tea", "红茶", "乌龙")
    row = store.list_cards()[0]
    assert (row["text"], row["source"], row["hitCount"], row["arousal"]) == ("白茶", "chat", 5, .4)
    assert store.edit_text("tea", "白茶", "红茶")
    assert not store.edit_text("tea", "红茶", "过长" * 251)


def test_sensitive_memory_requires_confirmation():
    from app.agents.memory.privacy import sensitive_memory
    from app.agents.prompting.companion_policy import Decision, evaluate_tool
    assert sensitive_memory({"content": "邮箱 name@example.com"})
    assert sensitive_memory("验证码")
    assert not sensitive_memory("我喜欢红茶")
    assert evaluate_tool(None, "remember_fact", Decision.CONFIRM).decision == Decision.CONFIRM


def test_edit_undo_through_panel_preserves_unsent_draft(qapp, monkeypatch):
    m = _store()
    dlg = MemoryDialog(m)
    dlg.new_edit.setText("未保存草稿")
    item = m.all()[0]
    changed = []
    monkeypatch.setattr(m, "edit_text", lambda *args: changed.append(args) or True)
    dlg._begin_edit(item)
    dlg.new_edit.setText("更正之后")
    dlg._on_add()
    assert dlg.new_edit.text() == "未保存草稿"
    dlg._undo_edit()
    assert changed == [(item.id, item.content, "更正之后"), (item.id, "更正之后", item.content)]
    dlg.close()


def test_panel_sensitive_add_defaults_to_no(qapp, monkeypatch):
    from app.core.qt.qt_compat import QMessageBox
    m = _store()
    dlg = MemoryDialog(m)
    dlg.new_edit.setText("邮箱 name@example.com")
    calls = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: calls.append(a[-1]) or QMessageBox.No)
    dlg._on_add()
    assert calls == [QMessageBox.No] and m.count() == 3
    dlg.close()
