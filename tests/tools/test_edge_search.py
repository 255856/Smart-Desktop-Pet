"""离线验证搜索提交边界，不打开浏览器、不向网络发请求。"""
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from app.agents.prompting.intent import edge_search_query, linked_desktop_task
from app.infra import edge_search as edge, windows_desktop
from app.infra.desktop_plan import Stop, UnverifiedAction, Window, bind, confirmation, run_steps, validate

QUERY = "什么是agent？"
STEP = dict(window="Edge", action="search", text=QUERY)
HOME = "https://cn.bing.com/"
RESULT = HOME + "search?q=" + quote(QUERY)


@pytest.mark.parametrize("request_text", [
    "打开桌面的edge浏览器，在输入框输入“什么是agent？”进行搜索",
    "用 Edge 搜索什么是agent？", "在 Microsoft Edge 里查一下「什么是agent？」",
    "打开 Edge 输入什么是agent？然后搜索", "Edge 搜一搜 '什么是agent？'",
])
def test_edge_requires_the_exact_query(request_text):
    assert edge_search_query(request_text) == QUERY
    assert linked_desktop_task(request_text)
    assert not linked_desktop_task(request_text + "，顺便提醒我明天开会")


@pytest.mark.parametrize("text", [
    "不要打开Edge搜索天气", "打开 Edge 只输入“测试”", "用Edge搜一下“测试”但不要提交",
    "打开Edge，在搜索框输入“测试”", "用 Edge 输入“进行搜索”", "搜索Edge教程",
    "在Edge中怎么搜索猫", "提醒我在Edge中搜索猫", "打开Edge搜索“猫”和“狗”",
    "在 Edge 输入“猫”，不搜索", "我昨天用 Edge 搜索过什么", "帮我搜索 edge 浏览器",
])
def test_mentions_and_input_only_do_not_allow_submission(text):
    assert not edge_search_query(text)


def test_search_has_a_separate_confirmation_and_no_existing_scope():
    assert bind([STEP], [Window(9, 2, "日常窗口", "msedge.exe", 10)], 9) == {}
    prompt = confirmation([STEP], {})
    assert all(part in prompt for part in ("访客", "必应", QUERY, "提交"))
    with pytest.raises(Stop, match="独立确认"):
        run_steps([STEP], {}, None)
    for steps in ([STEP, STEP], [dict(STEP, window="其他")], [dict(STEP, send=False)],
                  [dict(STEP, target="登录")], [dict(STEP, text="我的密码")],
                  [dict(STEP, text="a\nb")], [dict(STEP, text="测试" * 101)]):
        with pytest.raises(Stop):
            validate(steps)


def test_guest_suffix_and_bing_origin_are_exact():
    assert edge._guest("主页 - [访客] - Microsoft\u200b Edge")
    assert edge._guest("Bing - Guest - Microsoft Edge")
    assert not edge._guest("主页 - [访客] - 个人 - Microsoft Edge")
    assert not edge._guest("主页 - Microsoft Edge")
    assert edge._bing(HOME) and edge._bing(RESULT + "&form=QBLH", QUERY)
    for url in ["http://bing.com/", "https://www.bing.com.evil.invalid/",
                "https://cn.bing.com@evil.invalid/", "https://cn.bing.com/other", RESULT, None]:
        assert not edge._bing(url)
    for url in (HOME, RESULT + "&q=extra", RESULT + "x", HOME + "search#q=" + quote(QUERY)):
        assert not edge._bing(url, QUERY)


@pytest.mark.parametrize("scenario", ["success", "cancel", "busy", "changed", "edited", "wrong_url", "replaced"])
def test_search_waits_for_controls_and_never_replays(monkeypatch, scenario):
    w = Window(9, 23, "主页 - [访客] - Microsoft Edge", "msedge.exe", 7)
    actions = []
    edit = SimpleNamespace(CurrentValue="原有内容" if scenario == "busy" else "", CurrentIsReadOnly=False)
    def fill(value):
        actions.append("fill")
        edit.CurrentValue = "错误" if scenario == "edited" else value
    edit.SetValue = fill
    invoked = SimpleNamespace(Invoke=lambda: actions.append("click"))
    pattern = SimpleNamespace(QueryInterface=lambda _: invoked)
    attempts = []
    def element(ui, window, aid):
        if aid == "sb_form_q":
            return edit
        if aid != ("sb_form_go" if actions else "search_icon"):
            return None
        attempts.append(aid)
        return SimpleNamespace(CurrentControlType=1, GetCurrentPattern=lambda _: pattern if len(attempts) > 1 else None)
    def address(ui, window):
        if "click" in actions:
            return RESULT if scenario != "wrong_url" else RESULT + "x"
        return HOME if not actions or scenario != "changed" else "https://example.org/"
    ui = SimpleNamespace(cancelled=lambda: scenario == "cancel", same_window=lambda _: True,
                         api=SimpleNamespace(UIA_ButtonControlTypeId=1, UIA_InvokePatternId=2,
                                             IUIAutomationInvokePattern=3))
    ticks = iter(range(50))
    monkeypatch.setattr(edge, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    monkeypatch.setattr(edge, "_launch", lambda: lambda: w)
    monkeypatch.setattr(edge, "_address", address)
    monkeypatch.setattr(edge, "_element", element)
    monkeypatch.setattr(edge, "_value", lambda ui, el: el)
    monkeypatch.setattr(windows_desktop, "identity", lambda _: None if scenario == "replaced" else w)
    if scenario == "success":
        assert "已核对" in edge.search(QUERY, ui)
        assert attempts == ["search_icon", "search_icon", "sb_form_go"]
        assert actions == ["fill", "click"]
    else:
        with pytest.raises(Stop if scenario in ("busy", "cancel") else UnverifiedAction):
            edge.search(QUERY, ui)
        if scenario in ("wrong_url", "replaced"):
            assert actions == ["fill", "click"]
        elif scenario in ("edited", "changed"):
            assert actions == ["fill"]
        else:
            assert not actions
