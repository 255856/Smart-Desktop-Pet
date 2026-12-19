"""桌宠验收时出现的跨应用任务。仅临时文件、内存界面。"""
import pytest
from app.agents.prompting.intent import detect_action_intent
from app.infra.desktop_plan import Window, Stop, bind, run_steps, confirmation, validate
from app.infra.windows_desktop import Node
from tests.tools.test_desktop_control import Screen


@pytest.mark.parametrize("text,expected", [
    ("把我桌面上的那个新建文本文档删了", "recycle"),
    ("删除这个文件", "recycle"),
    ("打开谷歌浏览器搜索“示例图片”", "desktop"),
    ("你点开网易云音乐搜索“爱错”这首歌", "desktop"),
    ("现在打开网易云了，你搜索一下“爱错”", "desktop"),
    ("我已经打开网易云音乐了，请搜索一下“爱错”", "desktop"),
    ("我是让你打开我电脑上的网易云并且搜索：爱错", "desktop"),
    ("浏览器点开哔哩哔哩，并且在哔哩哔哩搜索\"大肥鱼美图\"", "web_search"),
    ("浏览器点开抖音搜索大肥鱼", "web_search"),
    ("计算器现在是1314，把4删除", "desktop"),
])
def test_intents(text, expected):
    assert detect_action_intent(text) == expected


def test_recycle_file_review_and_identity(tmp_path, monkeypatch):
    from app.agents.tools import _recycle
    from app.agents.tools import _filesearch
    monkeypatch.setattr(_filesearch, "safe_roots", lambda: [tmp_path])
    f = tmp_path / "临时样例.txt"
    f.write_text("测试", encoding="utf-8")
    target = _recycle.prepare(str(f))
    assert str(f) in target.review() and "回收站" in target.review()
    assert target.matches()
    f.write_text("新的测试", encoding="utf-8")
    assert not target.matches()
    for bad in (tmp_path, tmp_path / "missing", "relative.txt", tmp_path / ".." / "wrong.txt"):
        with pytest.raises(ValueError):
            _recycle.prepare(str(bad))


def test_named_process_not_title():
    app = Window(1, 2, "歌名 - 歌手", "cloudmusic.exe", 5)
    fake = Window(2, 3, "网易云音乐", "msedge.exe", 5)
    for alias in ("网易云", "网易云音乐", "cloudmusic.exe"):
        assert bind([dict(action="observe", window=alias)], [fake, app], 2)[alias] == app
    with pytest.raises(Stop):
        bind([dict(action="observe", window="网易云")], [fake], 2)


def test_desktop_basename_requires_literal_unique_target(tmp_path, monkeypatch):
    from app.agents.tools import _recycle, _filesearch
    monkeypatch.setattr(_filesearch, "safe_roots", lambda: [tmp_path])
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    root = tmp_path / "Desktop"
    root.mkdir()
    doc = root / "新建文本文档.txt"
    doc.write_text("temporary")
    text = "把我桌面上的那个新建文本文档删了"
    target = _recycle.requested_target("新建文本文档", text)
    assert target.path == doc
    for path in ("新建", "新建文本文档.txt", "../新建文本文档", "其他文件"):
        with pytest.raises(ValueError):
            _recycle.requested_target(path, text)
    doc.with_suffix(".docx").write_text("ambiguous")
    with pytest.raises(ValueError):
        _recycle.requested_target("新建文本文档", text)


@pytest.mark.parametrize("name", ["谷歌浏览器", "Chrome", "网易云音乐"])
def test_confirm_actual_destination(name):
    step = dict(action="search", window=name, text="测试")
    validate([step])
    text = confirmation([step], {} if name != "网易云音乐" else {name: Window(1,2,"听歌","cloudmusic.exe",3)})
    assert ("Chrome" if name != "网易云音乐" else "网易云音乐") in text
    assert "测试" in text


def test_backspace_checks_display_and_never_repeats():
    calc = Window(1, 2, "计算器", "CalculatorApp.exe", 5)
    screen = Screen()
    step = {"action": "click", "target": "#backSpaceButton", "window": "计算器"}
    def scan(*_):
        return [Node("Backspace", "按钮", "backSpaceButton"),
                Node("显示为 " + (after if screen.actions else "1,314"), "文字", "CalculatorResults")]
    screen.scan = scan
    after = "131"
    assert "131" in run_steps([step], {"计算器": calc}, screen)[0]
    screen.actions.clear()
    after = "1,314"
    with pytest.raises(Stop):
        run_steps([step], {"计算器": calc}, screen, clock=iter(range(50)).__next__, sleep=lambda _: None)
    assert len(screen.actions) == 1


def test_backspace_does_not_erase_formula_or_clear_completed_result():
    screen = Screen()
    screen.scan = lambda *_: [Node("退格", "按钮", "backSpaceButton"),
                              Node("1,314", "文字", "CalculatorResults"),
                              Node("1300+14=", "文字", "CalculatorExpression")]
    with pytest.raises(Stop, match="运算结果 1314"):
        run_steps([dict(window="计算器", action="click", target="退格")],
                  {"计算器": Window(1, 2, "计算器", "CalculatorApp.exe", 5)}, screen)
    assert not screen.actions


def test_recheck_only_carries_forward_intent():
    from app.agents.prompting.intent import desktop_search
    for text in ("我已经打开窗口了啊", "你重新试一下"):
        assert detect_action_intent(text, previous="网易云音乐搜索“爱错”") == "desktop"
        assert desktop_search(text) is None


@pytest.mark.parametrize("text", ["删除提醒", "不要删掉文档", "如何删除文件", "删除计算器最后一位",
                                  "我已经把桌面的文件删除了", "请解释“删除文件”"])
def test_other_intents_cannot_authorize_file_recycling(text):
    from app.agents.prompting.intent import removal_request
    assert not removal_request(text)


def test_script_review_checks_the_entire_file(tmp_path, monkeypatch):
    from app.agents.tools import _runner
    monkeypatch.setattr(_runner, "_HOME", tmp_path)
    f = tmp_path / "sample.py"
    f.write_bytes(b"print('test')\n" + b" " * 65536 + b"# 1")
    before = _runner.review_script(str(f))
    assert "print" in before.preview() and "64 KiB" in before.preview()
    f.write_bytes(f.read_bytes()[:-1] + b"2")
    assert before != _runner.review_script(str(f))


def test_search_bound_to_exact_app_and_query():
    from app.agents.prompting.intent import matches_search, desktop_search
    from app.infra.edge_search import _chrome_address
    step = dict(window="Chrome", action="search", text="猫")
    assert matches_search(step, "打开谷歌浏览器搜索“猫”")
    assert not matches_search(step, "打开 Edge 搜索“猫”")
    assert not matches_search(step, "打开谷歌浏览器搜索“狗”")
    assert not desktop_search("能打开谷歌浏览器再搜索一下吗")
    assert _chrome_address("cn.bing.com/search?q=猫", "猫")
    for value in ("cn.bing.com.evil/search?q=猫", "http://bing.com/search?q=猫",
                  "bing.com/search?q=狗", "bing.com/search?q=猫&q=狗"):
        assert not _chrome_address(value, "猫")


@pytest.mark.parametrize("label,expected", [
    ("访客", True), ("Guest (2)", True), ("访客 (3)", True), ("个人访客", False),
    ("访客 (0)", False), ("Guest (2) - Work", False), ("访客页面", False),
])
def test_native_guest_counter(label, expected):
    from app.infra.edge_search import _guest_label
    assert _guest_label(label) == expected


@pytest.mark.parametrize("scenario", ["ok", "wrong", "ambiguous", "stale", "unverified", "reuse", "replace", "draft"])
def test_music_search_one_submit_and_no_play(monkeypatch, scenario):
    from types import SimpleNamespace as NS
    from app.infra import app_search as search
    from app.infra.desktop_plan import UnverifiedAction
    def node(name, role, left, right):
        return Node(name, role, element=NS(CurrentBoundingRectangle=NS(top=3, bottom=33, left=left, right=right)))
    edit, button = node("动态词", "输入框", 50, 180), node("search", "按钮", 10, 50)
    actions = []
    candidates = [button, edit]
    if scenario == "ambiguous":
        candidates.append(node("另一个", "输入框", 50, 180))
    def act(w, n, step, check, *, previous=""):
        if step["action"] == "input":
            assert previous == ("旧词" if scenario == "replace" else "")
        actions.append(step["action"])
    ui = NS(cancelled=lambda: False, tree=NS(CompareElements=lambda a, b: a is b), act=act)
    w = Window(1, 2, "标题", "cloudmusic.exe", 5)
    monkeypatch.setattr(search, "_controls", lambda *_: search.search_pair(candidates))
    monkeypatch.setattr(search, "current_window", lambda _: w)
    initial = {"reuse": "爱错", "replace": "旧词", "draft": "未提交"}.get(scenario, "")
    monkeypatch.setattr(search, "_value", lambda *_: NS(CurrentValue=(
        ("改写" if scenario == "wrong" else "爱错") if actions else initial)))
    monkeypatch.setattr(search, "_result_visible", lambda ui, window, query: scenario in ("stale", "reuse")
                        or (query == "旧词" and scenario == "replace")
                        or (scenario in ("ok", "replace") and actions == ["input", "click"]))
    monkeypatch.setattr(search, "time", NS(monotonic=iter(range(50)).__next__, sleep=lambda _: None))
    if scenario in ("ok", "replace", "reuse"):
        assert "未播放" in search.search(ui, w, "爱错")
    else:
        with pytest.raises(Stop if scenario in ("ambiguous", "stale", "draft") else UnverifiedAction):
            search.search(ui, w, "爱错")
    assert actions == ({"ambiguous": [], "stale": [], "reuse": [], "draft": [],
                       "wrong": ["input"]}.get(scenario, ["input", "click"]))


def test_unverified_claims_are_not_shown_as_success():
    from app.agents.prompting.reply_guard import receipt_reply
    text = receipt_reply("小明已经收到了！搜索结果页已经加载。今天是周五。", {"send_email", "open_website"})
    assert "已经收到" not in text and "已经加载" not in text and "周五" in text
    assert "发件服务器" in text and "还没核实" in text


@pytest.mark.parametrize("text,ambiguous", [
    ("搜索一下", True), ("打开 Chrome 搜索猫，算了。", True),
    ("我喜欢研究搜索", False), ("在 Edge 输入“今天几号”然后搜索", False),
    ("用 Chrome 搜索听不清", True), ("用 Chrome 搜索“听不清”", False),
])
def test_voice_ambiguity_preserves_normal_speech(text, ambiguous):
    from app.agents.prompting.intent import ambiguous_voice_action
    assert ambiguous_voice_action(text) == ambiguous
