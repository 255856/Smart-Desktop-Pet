"""网易云客户端的专用搜索和播放回执，离线复现启动和切歌。"""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from app.agents.prompting import intent
from app.infra import app_search as music, windows_desktop as desktop
from app.infra.desktop_plan import MusicOptions, Stop, UnverifiedAction, Window, confirmation

SONG = "人间白首"
STEP = dict(action="search", window="网易云音乐", text=SONG)
WINDOW = Window(10, 11, "网易云音乐", "cloudmusic.exe", 42)


@pytest.mark.parametrize("text,launch,play", [
    ("打开网易云音乐搜索“人间白首”并播放", True, True),
    ("帮我启动网易云音乐，搜索“人间白首”并播放", True, True),
    ("点开网易云并且搜索《人间白首》，然后播放。", True, True),
    ("在网易云搜索人间白首并播放", False, True),
    ("我已经打开网易云音乐了，请搜索一下“人间白首”", False, False),
    ("在网易云搜索“人间白首”，不要播放", False, False),
    ("打开网易云搜索“人间白首”", True, False),
])
def test_only_the_current_request_sets_music_permissions(text, launch, play):
    assert intent.desktop_search(text) == ("网易云音乐", SONG)
    options = intent.music_options(text)
    assert (options.launch, options.play) == (launch, play)
    scope = {} if launch else {STEP["window"]: WINDOW}
    prompt = confirmation([STEP], scope, music=options)
    assert ("启动" in prompt) == launch
    assert ("播放记录" in prompt) == play
    assert ("不播放" in prompt) != play


@pytest.mark.parametrize("text", [
    "不要打开网易云搜索“人间白首”并播放", "在 Edge 搜索“人间白首”并播放",
    "告诉我怎么在网易云搜索“人间白首”并播放", "在网易云搜索“人间白首并播放”",
    "在网易云搜索“人间白首”并播放吗？", "网易云搜索“人间白首”，不播放",
    "在网易云搜索“人间白首”并播放第二首", "解释“打开网易云搜索《人间白首》并播放”",
])
def test_mentions_and_negations_cannot_enable_playback(text):
    options = intent.music_options(text)
    assert not options or not options.play


def test_music_title_only_can_change_inside_music_operation(monkeypatch):
    now = replace(WINDOW, title="人间白首 - 歌手")
    monkeypatch.setattr(desktop, "identity", lambda _: now)
    monkeypatch.setattr(music, "_main_window", lambda _: True)
    assert music.current_window(WINDOW) == now
    assert not desktop.WindowsDesktop.same_window(None, WINDOW)
    for change in (dict(pid=42), dict(started=123), dict(exe="other.exe"), dict(title="登录")):
        now = replace(WINDOW, **change)
        with pytest.raises(Stop):
            music.current_window(WINDOW)
    now = WINDOW
    monkeypatch.setattr(music, "_main_window", lambda _: False)
    with pytest.raises(Stop):
        music.current_window(WINDOW)


@pytest.mark.parametrize("scenario", ["play", "already", "wrong", "absent", "cancel", "changed"])
def test_music_playback_never_toggles_twice(monkeypatch, scenario):
    actions = []
    button = desktop.Node("play 播放", "按钮", element=object())
    ui = NS(tree=NS(CompareElements=lambda a, b: a is b),
            act=lambda w, n, step, check: actions.append(step["target"]))
    monkeypatch.setattr(music, "time", NS(monotonic=iter(range(100)).__next__, sleep=lambda _: None))
    monkeypatch.setattr(music, "_playing", lambda *_: scenario == "already" or
                        (scenario == "play" and bool(actions)))
    buttons = iter([button, replace(button, element=object()) if scenario == "changed" else button])
    monkeypatch.setattr(music, "_play_button", lambda *_: None if scenario == "absent" else next(buttons, button))

    def check():
        if scenario == "cancel":
            raise Stop("已取消")
    if scenario in ("play", "already"):
        assert "正在播放" in music.play_result(ui, WINDOW, SONG, check)
    else:
        with pytest.raises(UnverifiedAction if scenario == "wrong" else Stop):
            music.play_result(ui, WINDOW, SONG, check)
    assert len(actions) == int(scenario in ("play", "wrong"))


def test_cold_start_waits_and_binds_once(monkeypatch):
    import psutil
    ui = NS(cancelled=lambda: False)
    attempts = []
    snapshots = iter([[], [], [], [WINDOW]])
    monkeypatch.setattr(music, "main_windows", lambda **kw: next(snapshots))
    monkeypatch.setattr(music, "time", NS(monotonic=iter(range(50)).__next__, sleep=lambda _: None))
    monkeypatch.setattr(music, "_launch", lambda: attempts.append(1) or NS(samefile=lambda p: p == "installed"))
    monkeypatch.setattr(psutil, "Process", lambda pid: NS(exe=lambda: "installed"))
    monkeypatch.setattr(music, "search", lambda ui, window, query, play: (window, query, play))
    with pytest.raises(Stop, match="请先打开"):
        music.run_music(ui, STEP, None, MusicOptions(play=True))
    assert not attempts
    assert music.run_music(ui, STEP, None, MusicOptions(True, True)) == (WINDOW, SONG, True)
    assert music.run_music(ui, STEP, WINDOW, MusicOptions(True, False)) == (WINDOW, SONG, False)
    assert attempts == [1]


def test_no_launch_after_cancel_or_multiple_windows(monkeypatch):
    monkeypatch.setattr(music, "_launch", lambda: pytest.fail("不能启动新进程"))
    monkeypatch.setattr(music, "main_windows", lambda **kw: [WINDOW, replace(WINDOW, hwnd=12)])
    for cancel, reason in [(True, "取消"), (False, "多个")]:
        with pytest.raises(Stop, match=reason):
            music.run_music(NS(cancelled=lambda: cancel), STEP, None, MusicOptions(True, True))


def test_restore_rechecks_minimized_window_and_never_launches(monkeypatch):
    import ctypes
    import sys
    restored = []
    monkeypatch.setattr(music, "_launch", lambda: pytest.fail("不能启动新进程"))
    monkeypatch.setitem(sys.modules, "win32gui", NS(IsIconic=lambda hwnd: True))
    user32 = NS(ShowWindowAsync=lambda hwnd, mode: restored.append(hwnd))
    monkeypatch.setattr(ctypes, "windll", NS(user32=user32), raising=False)
    monkeypatch.setattr(music, "main_windows", lambda minimized=False: [WINDOW] if minimized else [after])
    monkeypatch.setattr(desktop, "identity", lambda hwnd, allow_minimized: WINDOW)
    ui = NS(cancelled=lambda: False)
    after = replace(WINDOW, title="上一首 - 歌手")
    assert music._open_window(ui, STEP) == after
    assert restored == [WINDOW.hwnd]
    after = replace(WINDOW, pid=99)
    with pytest.raises(Stop, match="已更换"):
        music._open_window(ui, STEP)


@pytest.mark.parametrize("scenario", ["playing", "paused", "stale_title", "wrong_song", "missing"])
def test_playback_requires_song_and_pause_state_in_same_bar(monkeypatch, scenario):
    button = NS(CurrentName="play" if scenario == "paused" else "pause")
    label = NS(CurrentControlType=1, CurrentIsOffscreen=False, CurrentProcessId=WINDOW.pid)
    def find(scope, query):
        assert query == SONG
        return NS(Length=int(scenario != "wrong_song"), GetElement=lambda _: label)
    bar = NS(CurrentProcessId=WINDOW.pid, FindAll=find)
    ui = NS(api=NS(UIA_AutomationIdPropertyId=1, UIA_NamePropertyId=2, UIA_TextControlTypeId=1,
                   TreeScope_Children=3), tree=NS(CreatePropertyCondition=lambda prop, name: name,
                                                 ControlViewWalker=NS(GetParentElement=lambda _: bar)))
    def unique(ui, window, prop, value):
        assert value == "btn_pc_minibar_play"
        return None if scenario == "missing" else button
    monkeypatch.setattr(music, "_unique_button", unique)
    now = WINDOW if scenario == "stale_title" else replace(WINDOW, title=SONG + " - 歌手")
    monkeypatch.setattr(music, "current_window", lambda _: now)
    assert music._playing(ui, WINDOW, SONG) == (scenario == "playing")


def test_search_receipt_survives_playback_failure(monkeypatch):
    from app.agents.runtime.events import AgentEvent, RunContext
    from app.agents.runtime.outcomes import reduce_run_outcome
    from app.agents.runtime.request_budget import RequestBudget
    monkeypatch.setattr(music, "_submit", lambda *_: "已核对搜索结果。")
    def fail(*args):
        raise failure("无法核实播放。")
    monkeypatch.setattr(music, "play_result", fail)
    failure = Stop
    assert music.search(None, WINDOW, SONG, play=True) == {"not_played": "已核对搜索结果。无法核实播放。"}
    ctx = RunContext("run", "run", "test", RequestBudget())
    event = AgentEvent("tool", "run", dict(tool_name="desktop_control", status="error",
                                          error_code="desktop_music_partial"))
    assert reduce_run_outcome(ctx, [event]).status == "partial"
    failure = UnverifiedAction
    with pytest.raises(UnverifiedAction, match="已核对搜索结果。无法核实播放"):
        music.search(None, WINDOW, SONG, play=True)


@pytest.mark.parametrize("scenario", ["ok", "wrong_song", "other_process", "hidden", "wrong_order"])
def test_song_must_be_the_first_result_next_to_play(monkeypatch, scenario):
    art = NS(CurrentControlType=1, CurrentProcessId=11, CurrentIsOffscreen=False,
             CurrentBoundingRectangle=NS(top=10, bottom=60, right=30))
    label = NS(CurrentControlType=2, CurrentName=SONG if scenario != "wrong_song" else "人间白首 (翻唱)",
               CurrentIsOffscreen=scenario == "hidden", CurrentProcessId=22 if scenario == "other_process" else 11,
               CurrentBoundingRectangle=NS(top=11, bottom=22, left=32))
    button = NS(CurrentBoundingRectangle=NS(bottom=25 if scenario == "wrong_order" else 9), CurrentAutomationId="")
    ui = NS(api=NS(UIA_ImageControlTypeId=1, UIA_TextControlTypeId=2, UIA_NamePropertyId=3),
            tree=NS(ControlViewWalker=NS(GetNextSiblingElement=lambda el: art if el is button else label)))
    monkeypatch.setattr(music, "_unique_button", lambda *_: button)
    monkeypatch.setattr(music, "_controls", lambda *_: (None, None))
    monkeypatch.setattr(music, "_value", lambda *_: NS(CurrentValue=SONG))
    monkeypatch.setattr(music, "_result_visible", lambda *_: True)
    assert bool(music._play_button(ui, WINDOW, SONG)) == (scenario == "ok")
