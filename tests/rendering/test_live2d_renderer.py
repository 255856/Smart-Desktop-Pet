"""Live2D renderer 单元测试（不依赖 PyQtWebEngine 实际加载）。"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402


def test_display_texture_preserves_alpha_original_and_invalidates_cache(tmp_path):
    from PIL import Image
    from app.infra.rendering.texture_cache import display_texture
    source = tmp_path / "texture.png"
    Image.new("RGBA", (3072, 1536), (40, 70, 90, 128)).save(source)
    original = source.read_bytes()
    cache = tmp_path / "cache"
    result = display_texture(source, 1024, cache_dir=cache)
    assert result != source and source.read_bytes() == original
    with Image.open(result) as image:
        assert image.size == (1024, 512)
        assert image.getpixel((500, 250))[3] == 128
    assert display_texture(source, 1024, cache_dir=cache) == result
    assert display_texture(source, 0, cache_dir=cache) == source
    Image.new("RGBA", (3072, 1536), (20, 40, 80, 255)).save(source)
    assert display_texture(source, 1024, cache_dir=cache) != result


def test_model_http_only_downsizes_registered_textures(tmp_path, monkeypatch):
    import io
    import json
    import threading
    from http.server import ThreadingHTTPServer
    from urllib.request import urlopen
    from PIL import Image
    from app.infra.rendering.live2d_renderer import _make_handler
    monkeypatch.setenv("DESKTOP_PET_LIVE2D_TEXTURE_LIMIT", "512")
    image = Image.new("RGBA", (1024, 512), (10, 20, 30, 128))
    for name in ("texture.png", "preview.png"):
        image.save(tmp_path / name)
    payload = json.dumps({"FileReferences": {"Textures": ["texture.png"]}}).encode()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(tmp_path, "test.model3.json", payload))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for asset in ("chaopin_actions.svg", "chaopin_actions.js"):
            with urlopen(f"http://127.0.0.1:{server.server_port}/{asset}", timeout=5) as response:
                assert response.read() == (_PROJECT_ROOT / "app/infra/rendering" / asset).read_bytes()
        art = tmp_path / "desktop-pet"
        art.mkdir()
        (art / "chaopin_actions.svg").write_bytes(b"<svg/>")
        (art / "chaopin_actions.js").write_bytes(b"ignored")
        for ext, expected in (("svg", b"<svg/>"), ("js", (_PROJECT_ROOT / "app/infra/rendering/chaopin_actions.js").read_bytes())):
            with urlopen(f"http://127.0.0.1:{server.server_port}/chaopin_actions.{ext}", timeout=5) as response:
                assert response.read() == expected
        for name, size in (("texture.png", (512, 256)), ("preview.png", (1024, 512))):
            with urlopen(f"http://127.0.0.1:{server.server_port}/model/{name}", timeout=5) as response:
                with Image.open(io.BytesIO(response.read())) as served:
                    assert served.size == size
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# ---------- 抽象基类：每个 abstract 方法都必须被覆盖 ----------
def test_pet_renderer_is_abstract():
    """PetRenderer 不能直接实例化（abstract class）。"""
    from app.infra.rendering.pet_renderer import PetRenderer
    with pytest.raises(TypeError):
        PetRenderer()


def test_pet_renderer_abstract_methods_count():
    """所有 abstract 方法数量 == 18。"""
    from app.infra.rendering.pet_renderer import PetRenderer
    assert len(PetRenderer.__abstractmethods__) == 18, (
        f"PetRenderer abstract 方法数变了：{sorted(PetRenderer.__abstractmethods__)}"
    )


def test_pet_renderer_compat_defaults():
    """基类默认实现：set_lock_first_idle / is_lock_first_idle / is_sleeping 都有 no-op 默认值。"""
    from app.infra.rendering.pet_renderer import PetRenderer
    # 用 _AbstractImpl 跳过 abstract 检查
    class _Stub(PetRenderer):
        def set_idle(self): pass
        def set_sleep(self): pass
        def set_wake(self): pass
        def set_thinking(self): pass
        def set_emotion(self, n): pass
        def play_reaction(self, w): pass
        def play_animation(self, n): pass
        def play_eat(self): pass
        def play_file(self): pass
        def play_spin(self): pass
        def play_stretch(self): pass
        def play_jump(self): pass
        def play_swim(self): pass
        def start_drag(self): pass
        def end_drag(self): pass
        def set_walk(self, d): pass
        def get_widget(self): return None
        def shutdown(self): pass
    s = _Stub()
    # 调用所有默认实现都不抛
    s.is_sleeping()
    s.set_parameter('p', 0.5)
    s.set_expression('e')
    s.set_emotion_reaction('happy')
    s.supports_expression_listing()
    s.list_expressions()


# ---------- sprite_renderer 实现完整性 ----------


# ---------- Live2DRenderer 实现完整性 ----------
def test_live2d_renderer_implements_all_abstract():
    from app.infra.rendering.live2d_renderer import Live2DRenderer
    from app.infra.rendering.pet_renderer import PetRenderer
    abstract = PetRenderer.__abstractmethods__
    missing = [m for m in abstract if not hasattr(Live2DRenderer, m)]
    assert missing == [], f"Live2DRenderer 缺方法：{missing}"


@pytest.fixture
def expressive_renderer(tmp_path, monkeypatch):
    """只替换 JS 传输和时钟，使用真实场景/别名/表情调度代码。"""
    import app.infra.rendering.live2d_renderer as lr
    from app.infra.rendering.live2d_model_profile import Live2DModelProfile, Category, MenuItem
    from app.infra.rendering.live2d_scene import SceneStore
    from unittest.mock import MagicMock

    r = object.__new__(lr.Live2DRenderer)
    face = Category("face", "表情", emotion=True, items=[
        MenuItem(name, name, "face", {param: 1.0})
        for name, param in (("笑", "Happy"), ("哭", "Sad"), ("羞", "Shy"), ("想", "Think"))
    ])
    r.profile = Live2DModelProfile(tmp_path, "fake", categories=[face],
        emotion_aliases={"happy": "笑", "sad": "哭", "shy": "羞"}, thinking_expr="想")
    r.scene_store = SceneStore(tmp_path / "scenes.json", r.profile)
    r._closed = r._sleeping = r._thinking = r._chat_emotion_active = False
    r._talking = r._dragging = False
    r._motion_name, r._motion_until = "", 0.0
    r._state_emotion_pending = r._random_enabled = r._random_busy = False
    r._ready = True
    r._current_emotion = r._state_emotion = "natural"
    r._chat_emotion_seq = 0
    r._current_scene = ""
    r._persist_sig = None
    r._scene_toggles, r._overlay_items, r._transient_toggles, r._expressions = [], [], [], []
    r._active_toggles = {}
    r._exclusive_items = {}
    r._saved_appearance = {}
    r._random_timer = MagicMock()
    js, timers = [], []
    r._js = js.append
    monkeypatch.setattr(lr.QTimer, "singleShot", lambda delay, callback: timers.append(callback))
    return r, js, timers


def test_reply_survives_state_ticks_then_restores_latest_background(expressive_renderer):
    r, js, timers = expressive_renderer
    assert r.set_chat_emotion("love")
    assert r._current_emotion == "羞" and '"Shy"' in js[-1]
    count = len(js)
    for _ in range(10):
        r.set_state_emotion("sad")
    assert len(js) == count  # 每秒状态刷新不能盖住聊天表情。
    timers[-1]()
    assert r._current_emotion == "哭" and '"Sad"' in js[-1]
    assert not r._chat_emotion_active


@pytest.fixture
def cat_renderer(expressive_renderer):
    from app.infra.rendering.live2d_model_profile import Category, MenuItem
    r, js, timers = expressive_renderer
    r.profile.name = "超频猫猫"
    r.profile.emotion_category().items.extend(
        MenuItem(n, n, "face", {n: 1.}) for n in ("黑眼圈", "星星眼", "哭哭眼", "高光", "四周星星"))
    r.profile.categories.append(Category("gesture", "手势", items=[
        MenuItem(n, n, "gesture", {n: 1.}) for n in ("右比耶", "右打招呼", "比心", "拿手机", "前倾")]))
    return r, js, timers


def test_gallery_previews_are_temporary_and_respect_manual_gestures(cat_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    from app.infra.rendering.state_motion import MOTION_SCENES
    r, js, _ = cat_renderer
    r.illustrations_ready, r._paused = True, False
    r.scene_store.overrides["idle_lonely"] = SceneBundle(toggles=["拿手机"])
    items = r.illustration_configs()
    assert {x["id"] for x in items} == MOTION_SCENES and len(items) == 8
    assert [x["id"] for x in items if x["covered"]] == ["idle_lonely"]
    for scene in MOTION_SCENES:
        assert not r.preview_illustration(scene)
        assert '"illustrated": true' in js[-1] and '"persistent": false' in js[-1]
    assert r.get_scene_bundle("idle_lonely").toggles == ["拿手机"]
    assert r.preview_illustration("fake")
    r._active_toggles["比心"] = []
    assert "手动" in r.preview_illustration("fed")
    r.illustrations_ready = False
    assert "就绪" in r.preview_illustration("fed")


def test_thinking_accepts_all_eight_motions_and_resets_independently(cat_renderer):
    import json
    from app.infra.rendering.live2d_scene import SceneStore
    from app.infra.rendering.state_motion import ILLUSTRATIONS
    from app.ui.ui_controller import UIController

    r, js, _ = cat_renderer
    r.illustrations_ready, r._paused = True, False
    r.activate_menu_item("gesture", "拿手机")

    class Controller(UIController):
        def __init__(self):
            pass

        def _live2d_renderer(self):
            return r

        def _live2d_models(self):
            return []

    controller = Controller()
    options = controller._control_appearance()["sceneMotions"]
    assert {item["id"]: item["name"] for item in options} == ILLUSTRATIONS
    assert len(options) == 8
    assert controller._live2d_scene_save("wake", {"motion": "cheerful"})["ok"]
    for motion, label in ILLUSTRATIONS.items():
        data = {"motion": motion, "emotion": "想", "toggles": ["比心"]}
        assert controller._live2d_scene_save("thinking", data)["ok"]
        r.scene_store = SceneStore(r.scene_store.path, r.profile)
        scenes = {s["id"]: s for s in controller._control_appearance()["scenes"]}
        assert scenes["thinking"]["bundle"]["motion"] == motion
        assert label in scenes["thinking"]["summary"]
        assert scenes["wake"]["bundle"]["motion"] == "cheerful"
        r.set_thinking()
        spec = json.loads(js[-1].split("playStateMotion(")[1][:-2])
        assert spec["scene"] == motion and spec["illustrated"]
        assert spec["persistent"] and not spec["loop"] and not r.is_sleeping()
        assert spec["params"]["Think"] == 1 and spec["params"]["比心"] == 0
        r.set_idle()
        assert not r._motion_active() and "拿手机" in r._active_toggles
        assert r.get_scene_bundle("thinking").toggles == ["比心"]
    assert not controller._live2d_scene_save("thinking", {"motion": "invalid"})["ok"]
    assert r.get_scene_bundle("thinking").motion == motion
    assert controller._live2d_scene_reset("thinking")["ok"]
    assert not r.get_scene_bundle("thinking").motion
    assert r.get_scene_bundle("wake").motion == "cheerful"


def test_motion_assignment_round_trip_and_trigger_lifetime(cat_renderer):
    import json
    from app.core.configuration.live2d_config import bundle_to_dict, dict_to_bundle, summarize
    from app.infra.rendering.live2d_scene import SceneStore
    r, js, _ = cat_renderer
    r.activate_menu_item("gesture", "拿手机")
    b = dict_to_bundle({"motion": "sleeping", "emotion": "笑", "hold_ms": 1800})
    r.set_scene_bundle("reminder", b)
    r.scene_store = SceneStore(r.scene_store.path, r.profile)
    assert bundle_to_dict(r.get_scene_bundle("reminder"))["motion"] == "sleeping"
    assert "抱着猫枕入睡" in summarize(b)
    assert r.trigger_scene("reminder")
    data = json.loads(js[-1].split("playStateMotion(")[1][:-2])
    assert data["scene"] == "sleeping" and data["illustrated"]
    assert not data["loop"] and not data["persistent"] and not r.is_sleeping()
    assert data["params"]["拿手机"] == 0 and "拿手机" in r._active_toggles
    r.reset_scene_bundle("reminder")
    assert not r.get_scene_bundle("reminder").motion
    for scene in ("chat_happy", "touch_head", "thinking", "dragging", "sleeping"):
        r.set_scene_bundle(scene, dict_to_bundle({"motion": "cheerful"}))
    r.set_chat_emotion("happy")
    assert '"scene": "cheerful"' in js[-1]
    r.set_talking(True)
    assert r._motion_name == "chat_happy"
    r.set_talking(False)
    r.play_reaction("head")
    assert r._motion_name == "touch_head"
    r.start_drag()
    assert r._motion_name == "dragging" and '"persistent": true' in js[-1]
    r.end_drag()
    assert not r._motion_active()
    r.set_thinking()
    assert r._motion_name == "thinking" and '"scene": "cheerful"' in js[-1]
    r.set_idle()
    assert not r._motion_active()
    r.set_sleep()
    assert r._motion_name == "sleeping" and '"loop": true' in js[-1]
    r.set_wake()
    assert not r._motion_active() and not r.is_sleeping()


def test_disabled_motion_and_legacy_scene(cat_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    from app.infra.rendering.state_motion import state_motion
    r, js, _ = cat_renderer
    original = SceneBundle.from_dict({"emotion": "笑"})
    assert state_motion(r.profile, "fed", original)["illustrated"]
    original.motion = "none"
    r.set_scene_bundle("fed", original)
    r.play_eat()
    assert '"illustrated": false' in js[-1] and '"curves": {}' in js[-1]
    r.set_scene_bundle("sleeping", SceneBundle(motion="none"))
    r.set_sleep()
    assert '"illustrated": false' in js[-1] and "ParamEyeLOpen" in js[-1]


def test_new_art_defaults_and_custom_gesture_priority(cat_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    from app.infra.rendering.state_motion import MOTION_SCENES, state_motion
    r, js, _ = cat_renderer
    for scene in MOTION_SCENES:
        bundle = r.get_scene_bundle(scene)
        motion = state_motion(r.profile, scene, bundle)
        assert motion["illustrated"] and not bundle.toggles
        assert not set(motion["params"]).intersection(r.profile.category("gesture").params())
    assert state_motion(r.profile, "fed", r.get_scene_bundle("fed"))["fallback"] == {"比心": 1.}
    r.scene_store.overrides["idle_lonely"] = SceneBundle(toggles=["拿手机"])
    assert r.trigger_scene("idle_lonely")
    assert '"illustrated": false' in js[-1]
    r.end_idle_scene()
    r.activate_menu_item("gesture", "比心")
    r.play_eat()
    assert '"illustrated": false' in js[-1]
    r._random_gesture = "比心"
    r.play_eat()
    assert '"illustrated": true' in js[-1]
    r.set_sleep()
    r.activate_menu_item("gesture", "右打招呼")
    assert r.is_sleeping() and any("stopIllustration" in call for call in js)
    assert r._random_gesture == ""


@pytest.mark.parametrize("item", ["前倾", "飞头", "外套", "袖子"])
def test_incompatible_appearance_skips_new_arms(cat_renderer, item):
    from app.infra.rendering.state_motion import state_motion
    r, _, _ = cat_renderer
    bundle = r.get_scene_bundle("fed")
    m = state_motion(r.profile, "fed", bundle, active_items=[item])
    assert not m["illustrated"] and not m["fallback"]
    bundle.toggles = [item]
    assert not state_motion(r.profile, "fed", bundle)["illustrated"]
    r.profile.name = "其他角色"
    bundle.toggles.clear()
    assert not state_motion(r.profile, "fed", bundle)["illustrated"]


def test_state_motion_does_not_change_saved_outfit_or_use_restore_timers(cat_renderer):
    r, js, timers = cat_renderer
    r.activate_menu_item("gesture", "拿手机")
    saved = r.export_appearance()
    r.play_eat()
    assert 'playStateMotion' in js[-1] and '"fed"' in js[-1]
    assert not timers and r.export_appearance() == saved
    r.set_thinking()
    assert '"thinking"' in js[-1] and not r.trigger_scene("cheerful")
    r.set_idle()
    assert r.export_appearance() == saved and not r.is_expression_busy()
    assert r.trigger_scene("voice_wake")
    r.set_chat_emotion("sad")
    assert any("stopStateMotion" in line for line in js)
    assert not r.trigger_scene("hungry")
    assert r.export_appearance() == saved


def test_state_motion_sleep_and_custom_overrides(cat_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    r, js, timers = cat_renderer
    r.scene_store.overrides["fed"] = SceneBundle()
    r.play_eat()
    assert not js
    r.scene_store.overrides["fed"] = SceneBundle(emotion="羞", hold_ms=2400)
    r.play_eat()
    assert 'Shy' in js[-1] and '2400' in js[-1]
    r.profile.sleep_motion_group = "Sleep"
    r.set_talking(True)
    r.set_sleep()
    assert not r._talking
    assert '"sleeping"' in js[-1]
    assert '"loop": true' in js[-1] and 'ParamEyeLOpen' in js[-1]
    assert not any("playMotion(" in code for code in js)
    count = len(js)
    r.set_thinking()
    r.play_eat()
    r.play_reaction("head")
    assert not r.trigger_scene("voice_wake") and len(js) == count
    r.set_wake()
    assert not r.is_sleeping() and r.trigger_scene("low_energy")
    r.activate_menu_item("gesture", "比心")
    assert not r.is_expression_busy()
    assert r.export_appearance()["gesture"] == ["比心"]


def test_state_motion_does_not_restart_or_cover_outfit_on_resume(cat_renderer):
    from unittest.mock import MagicMock
    r, js, _ = cat_renderer
    r._random_timer = MagicMock()
    r.trigger_scene("cheerful")
    r.pause()
    r.resume()
    assert not r._motion_active()
    r.set_sleep()
    r.pause()
    r.resume()
    assert r.is_sleeping() and r._motion_name == "sleeping"
    assert sum("playStateMotion" in line for line in js) == 2
    r.set_wake()
    assert not r._motion_active()


def test_state_motion_preview_is_finite_and_idle_override_does_not_leak(cat_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    r, js, _ = cat_renderer
    r.preview_bundle(SceneBundle(), scene_id="sleeping")
    assert '"loop": false' in js[-1] and '"persistent": false' in js[-1]
    assert not r.is_sleeping()
    r.scene_store.overrides["idle_lonely"] = SceneBundle(emotion="羞")
    assert r.trigger_scene("idle_lonely")
    assert '"Shy"' in js[-1] and '"persistent": true' in js[-1]
    r.end_idle_scene()
    assert not r._motion_active()
    r._paused = True
    assert not r.trigger_scene("voice_wake")
    r._paused = False
    r.start_drag()
    assert not r.trigger_scene("hungry")
    r.end_drag()
    assert r.trigger_scene("hungry")
    r.set_talking(True)
    assert not r._motion_active() and not r.trigger_scene("fed")


def test_unknown_model_does_not_get_cat_specific_motion(expressive_renderer):
    r, js, _ = expressive_renderer
    assert not r.trigger_scene("low_energy")
    assert not r.trigger_scene("cheerful")
    assert not js


def test_outfit_roundtrip_keeps_hair_and_accessories_but_not_emotion(expressive_renderer, tmp_path):
    import json
    from app.infra.rendering.live2d_model_profile import Category, MenuItem
    r, js, _ = expressive_renderer
    r.hide_watermark = False
    r.profile.categories.extend([
        Category('hair', '发型', mode='exclusive', hairstyle=True,
                 items=[MenuItem('short', '短发', 'hair', {'HairShort': 1})]),
        Category('outfit', '装扮', items=[MenuItem('hat', '帽子', 'outfit', {'Hat': 1})]),
        Category('motion', '动作', play=True, items=[MenuItem('wave', '挥手', 'motion', {})])])
    r.set_hairstyle('short')
    r.activate_menu_item('outfit', 'hat')
    r.set_emotion('笑')
    saved = r.export_appearance()
    assert saved == {'hair':['short'], 'outfit':['hat']}
    path = tmp_path / 'outfit.json'
    path.write_text(json.dumps(saved), encoding='utf-8')
    r.reset_all_appearance()
    r._ready = False
    r.restore_appearance(json.loads(path.read_text('utf-8')))
    assert r.get_appearance_selection()['hair'] == '__default__'
    r._ready = True
    r.restore_appearance(r._saved_appearance)
    assert r.get_appearance_selection()['hair'] == 'short'
    assert 'hat' in r.get_active_items() and r._current_emotion == 'natural'
    assert any('HairShort' in item for item in js)
    r.set_hairstyle('default')
    r.activate_menu_item('outfit', 'hat')
    assert r.export_appearance() == {'hair':[], 'outfit':[]}


def test_old_reply_timer_cannot_overwrite_new_reply_or_manual_selection(expressive_renderer):
    r, js, timers = expressive_renderer
    r.set_chat_emotion("happy")
    old = timers[-1]
    r.set_chat_emotion("sad")
    newer = timers[-1]
    old()
    assert r._current_emotion == "哭" and r._chat_emotion_active
    r.set_emotion("羞")
    newer()
    assert r._current_emotion == "羞" and '"Shy"' in js[-1]


def test_same_reply_emotion_replays_after_thinking_and_releases_thinking_flag(expressive_renderer):
    r, js, timers = expressive_renderer
    r.set_chat_emotion("happy")
    old = timers[-1]
    r.set_thinking()
    assert '"Think"' in js[-1]
    r.set_idle()
    assert not r._thinking
    assert r.set_chat_emotion("happy")
    assert '"Happy"' in js[-1]
    old()
    assert r._chat_emotion_active


def test_chat_timeout_during_thinking_does_not_erase_thinking_expression(expressive_renderer):
    r, js, timers = expressive_renderer
    r.set_chat_emotion("happy")
    done = timers[-1]
    r.set_thinking()
    r.set_state_emotion("sad")
    count = len(js)
    done()
    assert len(js) == count and r._thinking
    r.set_idle()
    assert '"Sad"' in js[-1]


def test_reply_does_not_interrupt_sleep_and_empty_override_is_respected(expressive_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    r, js, timers = expressive_renderer
    r.set_chat_emotion("happy")
    done = timers[-1]
    r.set_sleep()
    count = len(js)
    done()
    assert not r.set_chat_emotion("sad") and len(js) == count
    r.set_wake()
    r.scene_store.overrides["chat_happy"] = SceneBundle()
    count, timer_count = len(js), len(timers)
    assert r.set_chat_emotion("happy")
    assert len(js) == count and len(timers) == timer_count


def test_random_expression_waits_for_reply_and_missing_binding_is_reported(expressive_renderer, caplog):
    r, js, timers = expressive_renderer
    r._random_enabled = True
    r.set_chat_emotion("happy")
    count = len(js)
    r._on_random_timeout()
    assert len(js) == count
    assert not r.set_chat_emotion("not_supported")
    assert "未绑定表情" in caplog.text


def test_transient_and_action_timers_do_not_end_current_thinking(expressive_renderer):
    from app.infra.rendering.live2d_scene import SceneBundle
    r, js, timers = expressive_renderer
    r.set_thinking()
    r._play_transient_bundle(SceneBundle(emotion="哭"), 700)
    assert '"Sad"' in js[-1]
    for timer in list(timers):
        timer()
    r._idle_if_awake()
    assert r._thinking and '"Think"' in js[-1]
    r.set_sleep()
    count = len(js)
    r.set_thinking()
    assert len(js) == count and r._sleeping


# ---------- 工厂 ----------






# ---------- Live2D 模型 profile 动作映射完整性 ----------
def _env_dir(name: str) -> Path:
    """读环境变量目录；未设置时返回必定不存在的路径。

    不能写 Path(os.environ.get(X, ""))：空串会变成 Path(".")，而它 is_dir() 为 True，
    守卫失效后用例会拿项目根目录当 Live2D 模型目录去解析而失败。
    """
    raw = (os.environ.get(name) or "").strip()
    return Path(raw) if raw else Path("<unset>") / name


# 真实模型为版权资源、不入库；设置环境变量指向本地模型即可跑真实校验
_BINGTANG_DIR = _env_dir("PET_TEST_BINGTANG_DIR")
_CHAOPIN_DIR = _env_dir("PET_TEST_CHAOPIN_DIR")

requires_bingtang = pytest.mark.skipif(
    not _BINGTANG_DIR.is_dir(),
    reason="未设置 PET_TEST_BINGTANG_DIR（冰糖模型为版权资源，不入库）")
requires_chaopin = pytest.mark.skipif(
    not _CHAOPIN_DIR.is_dir(),
    reason="未设置 PET_TEST_CHAOPIN_DIR（超频猫猫模型为版权资源，不入库）")


def _profile_actions(model_dir: Path):
    from app.infra.rendering.live2d_model_profile import load_model_profile
    return load_model_profile(model_dir).actions


@requires_bingtang
def test_bingtang_action_map_coverage():
    """冰糖 profile 的动作映射应覆盖所有 play_animation 期望的关键字。"""
    actions = _profile_actions(_BINGTANG_DIR)
    expected = {"jump", "stretch", "spin", "swim", "eat", "file", "think",
                "tongue", "cheek"}
    assert expected.issubset(actions.keys()), (
        f"冰糖 actions 缺关键动作：{expected - set(actions.keys())}"
    )


@requires_bingtang
def test_bingtang_action_map_format():
    """动作映射每项按 kind 区分：pose 需 param/value，expr 需非空 params[{Id,Value,Blend}]。"""
    from app.infra.rendering.live2d_model_profile import load_model_profile
    profile = load_model_profile(_BINGTANG_DIR)
    for name, spec in profile.actions.items():
        assert spec.duration_ms > 0, f"actions[{name!r}] 缺 duration_ms"
        if spec.kind == "expr":
            assert spec.params, f"actions[{name!r}] 表情类缺非空 params"
            for p in spec.params:
                assert {"Id", "Value", "Blend"} <= set(p), (
                    f"actions[{name!r}] 表情参数格式错：{p}"
                )
                assert p["Blend"] in ("Add", "Multiply", "Overwrite"), (
                    f"actions[{name!r}] 非法 Blend：{p['Blend']}"
                )
        elif spec.kind == "pose":
            assert spec.param, f"actions[{name!r}] 姿态类缺 param"
        else:
            assert spec.kind == "item", f"actions[{name!r}] 未知 kind：{spec.kind}"
            assert profile.find_item(spec.item) is not None, (
                f"actions[{name!r}] 引用的条目不存在：{spec.item}"
            )


@requires_chaopin
def test_chaopin_action_map_format():
    """超频猫猫 profile：动作映射全部是有效条目引用。"""
    from app.infra.rendering.live2d_model_profile import load_model_profile
    profile = load_model_profile(_CHAOPIN_DIR)
    for name, spec in profile.actions.items():
        assert spec.kind == "item", f"超频猫猫 actions[{name!r}] 应引用条目"
        assert profile.find_item(spec.item) is not None, (
            f"超频猫猫 actions[{name!r}] 引用的条目不存在：{spec.item}"
        )


# ---------- Live2D SDK 文件已下载 ----------
# 注意：这里必须按项目根推导。早先写死 E:\study\desktop-pet\... 这样的本地
# 绝对路径，CI（windows-latest 的 D:\a\...）上路径不存在，这三个用例必挂。
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_cubism_sdk_files_exist():
    """PixiJS + Cubism 4 Core + pixi-live2d-display 插件已下载到项目本地。"""
    sdk_dir = _PROJECT_ROOT / "app" / "infra" / "rendering" / "cubism-sdk"
    pixi = sdk_dir / 'pixi.min.js'
    core = sdk_dir / 'live2dcubismcore.min.js'
    plugin = sdk_dir / 'cubism4.min.js'
    assert pixi.exists(), f"缺失: {pixi}"
    assert core.exists(), f"缺失: {core}"
    assert plugin.exists(), f"缺失: {plugin}"
    assert pixi.stat().st_size > 100_000, f"pixi.min.js 太小: {pixi.stat().st_size}"
    assert core.stat().st_size > 100_000, f"live2dcubismcore.min.js 太小: {core.stat().st_size}"
    assert plugin.stat().st_size > 50_000, f"cubism4.min.js 太小: {plugin.stat().st_size}"


# ---------- Live2D bridge HTML 关键加载逻辑 ----------
def test_bridge_html_uses_cubism4_stack():
    """bridge 必须加载官方 Cubism4 Core + 纯 cubism4 插件，并处理 process polyfill。"""
    bridge = _PROJECT_ROOT / "app" / "infra" / "rendering" / "live2d_bridge.html"
    content = bridge.read_text(encoding='utf-8')
    assert 'live2dcubismcore.min.js' in content
    assert 'cubism4.min.js' in content
    assert 'window.process' in content  # UMD 包需要 process.env.NODE_ENV
    # 不应再引用会因缺 Cubism2 Core 而顶层 throw 的 cubism2x4 合并版
    assert 'src="cubism-sdk/live2d.min.js"' not in content
    # PIXI v7 不能把 div 当 view 传入（getContext 报错）
    assert 'view: document.getElementById' not in content


# ---------- Live2D bridge HTML 存在 ----------
def test_bridge_html_exists():
    bridge = _PROJECT_ROOT / "app" / "infra" / "rendering" / "live2d_bridge.html"
    assert bridge.exists()
    content = bridge.read_text(encoding='utf-8')
    assert "loadModel" in content
    assert "setExpression" in content
    assert "setParam" in content
    assert "playCustomExpression" in content, "缺少自定义表情注册/播放（吐舌/鼓腮/思考/睡觉）"
    assert "resetExpressionState" in content, "缺少恢复自然表情"
    assert "hideWatermark" in content, "缺少 hideWatermark() 处理冰糖水印"
    # 新方案在 drawMesh 主 pass 跳过水印 drawable（含伪装成 ArtMesh 的烘焙文字层）
    assert "drawMesh" in content, "缺少 drawMesh 拦截水印"
    assert "WaterMark" in content, "缺少按名字识别版权卡片水印"
    assert "694" in content, "缺少冰糖模型指纹校验，换模型时可能误杀正常部件"


# ---------- 兼容旧 PetAnimator 接口 ----------


# ---------- 创建顺序 / 回落（P0：WebEngine 崩溃不许带走进程）----------
def _model_dir(tmp_path) -> Path:
    """最小的可用模型目录（只要有一个 *.model3.json）。"""
    d = Path(tmp_path) / "model"
    d.mkdir(exist_ok=True)
    (d / "test.model3.json").write_text(
        '{"Version": 3, "FileReferences": {}}', encoding="utf-8")
    return d


class _FakeSize:
    def width(self): return 320
    def height(self): return 320








def test_live2d_init_rejects_without_qapp(monkeypatch, tmp_path):
    """QApplication 未就绪时构造函数必须直接拒绝（不许悄悄去建 WebEngine）。"""
    import app.infra.rendering.live2d_renderer as lr_mod

    class _NoApp:
        @staticmethod
        def instance():
            return None

    monkeypatch.setattr(lr_mod, "QCoreApplication", _NoApp)
    with pytest.raises(RuntimeError, match="QApplication"):
        lr_mod.Live2DRenderer(model_dir=_model_dir(tmp_path), widget_size=(64, 64))


def test_live2d_defers_webengine_and_swallows_failure(qapp, monkeypatch, tmp_path):
    """WebEngine 推迟到首帧建；就算建失败也只降级，绝不向上抛。"""
    import app.infra.rendering.live2d_renderer as lr_mod

    class _BoomView:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("模拟 GPU 不可用")

    monkeypatch.setattr(lr_mod, "QWebEngineView", _BoomView)
    r = lr_mod.Live2DRenderer(model_dir=_model_dir(tmp_path),
                              widget_size=(64, 64), scale=0.5)
    try:
        # 构造阶段绝不能已经建过 WebEngine：先给的是透明占位容器
        assert r._webengine_built is False
        assert r._webengine_view is None
        assert r.view.__class__.__name__ == "QWidget"
        # 首帧回调：失败被吞成降级状态
        r._build_webengine()
        assert r._webengine_failed is True
        assert "WebEngine 创建失败" in (r._error or "")
        r._build_webengine()          # 幂等：失败后不重试
        assert r.is_ready() is False
        # shutdown 之后首帧回调必须变空操作（不许关了又建一个 WebEngine）
        r.shutdown()
        r._build_webengine()
        assert r._webengine_view is None
    finally:
        r.shutdown()




@pytest.mark.parametrize("problem", ["missing", "empty", "qapp", "dependency", "construct", "widget"])
def test_live2d_factory_reports_recoverable_failures(qapp, tmp_path, monkeypatch, problem):
    from app.infra.rendering import renderer_factory as factory
    from app.infra.rendering import live2d_renderer as live
    from app.core.qt.qt_compat import QSize
    model = tmp_path / "model"
    model.mkdir()
    if problem not in {"missing", "empty"}:
        (model / "model.model3.json").write_text("{}", encoding="utf-8")
    if problem == "qapp":
        monkeypatch.setattr(factory, "_qapp_ready", lambda: False)
    monkeypatch.setattr(live, "_WEB_ENGINE_AVAILABLE", problem != "dependency")
    closed = []
    class Fake:
        def __init__(self, **kwargs):
            if problem == "construct": raise RuntimeError("创建失败")
        def get_widget(self): return None
        def shutdown(self): closed.append(True)
    monkeypatch.setattr(live, "Live2DRenderer", Fake)
    with pytest.raises(factory.Live2DUnavailable):
        factory.create_renderer(window_size=QSize(100, 100),
            live2d_model_dir=None if problem == "missing" else model)
    assert closed == ([True] if problem == "widget" else [])


def test_pet_recovers_and_waits_for_actual_live2d_ready(qapp, tmp_path, monkeypatch):
    from app.ui.pet_window import PetWindow
    from app.infra.rendering import renderer_factory as factory
    from app.core.qt.qt_compat import QWidget
    pet = PetWindow(live2d_model_dir=tmp_path)
    assert pet.lifecycle == "recovery" and pet.renderer is None
    pet.set_idle()
    pet.play_emotion("happy")
    pet.show()
    class Fake:
        def __init__(self): self.widget = QWidget(); self.closed = False
        def get_widget(self): return self.widget
        def set_lifecycle_hooks(self, **hooks): self.hooks = hooks
        def get_renderer_type(self): return "live2d"
        def shutdown(self): self.closed = True; self.widget.deleteLater()
    renderer = Fake()
    monkeypatch.setattr(factory, "create_renderer", lambda **kwargs: renderer)
    try:
        pet.retry_live2d(tmp_path)
        assert pet.lifecycle == "loading"
        renderer.hooks["ready"]()
        assert pet.lifecycle == "ready"
        assert pet._look_timer.interval() == 33
        pet.on_renderer_idle(True)
        assert 33 < pet._look_timer.interval() <= 85
        pet.hide()
        assert not pet._look_timer.isActive()
        pet.on_renderer_idle(False)
        assert not pet._look_timer.isActive() and not pet._mask_timer.isActive()
        pet.show()
        assert pet._look_timer.isActive() and pet._look_timer.interval() == 33
        renderer.hooks["failed"]("资源错误")
        qapp.processEvents()
        assert pet.lifecycle == "recovery" and renderer.closed
        assert pet.renderer is None
        pet.hide(); pet.show()
    finally:
        pet.close(); pet.deleteLater(); qapp.processEvents()

@pytest.fixture
def binding_controller(cat_renderer):
    from app.ui.ui_controller import UIController
    renderer, _, _ = cat_renderer
    renderer.illustrations_ready, renderer._paused = True, False

    class Controller(UIController):
        def __init__(self):
            pass

        def _live2d_renderer(self):
            return renderer

        def _live2d_models(self):
            return []

    return Controller()


def test_all_behavior_scenes_survive_reload_and_reach_the_bridge(cat_renderer, binding_controller):
    import json
    from app.infra.rendering.live2d_scene import SceneStore, SCENE_IDS
    from app.infra.rendering.state_motion import ILLUSTRATIONS
    r, js, _ = cat_renderer
    controller = binding_controller
    scenes = controller._control_appearance()["scenes"]
    assert {s["id"] for s in scenes} == SCENE_IDS
    triggers = {
        "sleeping": r.set_sleep, "wake": r.set_wake, "idle": r.set_idle, "thinking": r.set_thinking,
        "dragging": r.start_drag, "talking": lambda: r.set_talking(True), "fed": r.play_eat,
        "touch_head": lambda: r.play_reaction("head"), "touch_body": lambda: r.play_reaction("body"),
        "walk": lambda: r.set_walk("left"), "crawl": lambda: r.set_crawl("right"),
        "edge_hide": lambda: r.set_edge_hide("left"), "random": r._on_random_timeout,
    }
    for idx, entry in enumerate(scenes):
        sid = entry["id"]
        motion = tuple(ILLUSTRATIONS)[idx % 8]
        assert controller._live2d_scene_save(sid, {"motion": motion})["ok"]
        r.scene_store = SceneStore(r.scene_store.path, r.profile)
        r._random_enabled = sid == "random"
        if sid == "wake":
            r.set_sleep()
        js.clear()
        if sid.startswith("chat_"):
            r.set_chat_emotion(sid[5:])
        elif sid in triggers:
            triggers[sid]()
        else:
            r.trigger_scene(sid)
        commands = [json.loads(line.split("playStateMotion(")[1][:-2])
                    for line in js if "playStateMotion(" in line]
        assert len(commands) == 1, (sid, js)
        assert commands[0]["scene"] == motion and commands[0]["illustrated"], sid
        assert r._motion_name == sid
        r._cancel_chat_emotion()
        r.set_talking(False)
        r.set_wake()
        r.end_drag()
        r.set_idle()
        assert controller._live2d_scene_reset(sid)["ok"]
        assert not r.scene_is_overridden(sid)


def test_tool_hooks_custom_motion_roundtrip_update_and_unbind(cat_renderer, binding_controller):
    import json
    from app.infra.rendering.live2d_scene import SceneStore, TOOL_ACTION_HOOKS
    from app.infra.rendering.state_motion import ILLUSTRATIONS
    from app.agents.tools._pet import ANIMATIONS, EMOTIONS
    r, js, _ = cat_renderer
    c = binding_controller
    r.profile.actions["special"] = object()
    assert {k for k, _ in TOOL_ACTION_HOOKS} == set(ANIMATIONS) - set(EMOTIONS)
    hooks = [h["key"] for h in c._control_appearance()["hooks"] if h["key"]]
    assert "special" in hooks
    for i, key in enumerate(hooks):
        motion = tuple(ILLUSTRATIONS)[i % 8]
        request = {"name": key, "hook": key, "bundle": {"motion": motion}, "hold_ms": 3200}
        saved = c._live2d_action_save(request)
        assert saved["ok"] and saved["id"]
        assert not c._live2d_action_save(request)["ok"]
        r.scene_store = SceneStore(r.scene_store.path, r.profile)
        action = c._control_appearance()["actions"][-1]
        assert action["bundle"]["motion"] == motion and action["bundle"]["hold_ms"] == 3200
        assert c._live2d_model_action_play(key)["ok"]
        spec = json.loads(js[-1].split("playStateMotion(")[1][:-2])
        assert spec["scene"] == motion and spec["duration"] == 3200
        assert not spec["persistent"] and not spec["loop"]
        assert c._live2d_action_save(dict(request, id=saved["id"], hook="", bundle={"motion": "fed"}))["ok"]
        r.scene_store = SceneStore(r.scene_store.path, r.profile)
        assert not r.scene_store.custom_by_hook(key)
        assert c._live2d_action_play(saved["id"])["ok"]
        assert '"scene": "fed"' in js[-1]
    assert not c._live2d_action_save({"hook": "missing", "bundle": {"motion": "fed"}})["ok"]
    assert not c._live2d_action_save({"hook": "jump", "bundle": {"motion": "missing"}})["ok"]
    assert not c._live2d_scene_save("missing", {"motion": "fed"})["ok"]


def test_disabled_touch_and_legacy_tool_emotions(cat_renderer, binding_controller):
    r, js, _ = cat_renderer
    assert binding_controller._live2d_scene_save("touch_head", {"motion": "none"})["ok"]
    r.play_reaction("head")
    assert not js
    for key, name in (("think", "thinking"), ("fear", "scared"), ("doubt", "confused"),
                      ("surprise", "surprised"), ("pride", "proud")):
        assert binding_controller._live2d_scene_save("chat_" + name, {"motion": "fed"})["ok"]
        assert r.set_chat_emotion(key)
        assert r._motion_name == "chat_" + name


def test_runtime_models_inherit_once_then_save_independently(tmp_path, cat_renderer):
    from app.infra.rendering.live2d_scene import SceneStore, SceneBundle
    r, _, _ = cat_renderer
    legacy = SceneStore(tmp_path / "runtime.json", r.profile)
    legacy.set_bundle("idle", SceneBundle(motion="fed"))
    for name in ("first", "second"):
        store = SceneStore.for_model(tmp_path, tmp_path / name / "runtime", r.profile)
        assert store.effective_bundle("idle").motion == "fed"
        store.set_bundle("idle", SceneBundle(motion="thinking"))
    assert (tmp_path / "first.runtime.json").is_file()
    assert (tmp_path / "second.runtime.json").is_file()
    assert SceneStore(legacy.path).effective_bundle("idle").motion == "fed"


def test_tool_and_actual_feeding_have_separate_bindings_during_chat(cat_renderer, binding_controller):
    r, js, _ = cat_renderer
    c = binding_controller
    assert c._live2d_action_save({"name": "表演", "hook": "eat", "bundle": {"motion": "cheerful"}})["ok"]
    assert c._live2d_scene_save("fed", {"motion": "hungry"})["ok"]
    assert c._live2d_scene_save("chat_happy", {"motion": "voice_wake"})["ok"]
    r.set_thinking()
    r.play_eat()
    assert '"scene": "hungry"' in js[-1]
    r.play_animation("eat")
    assert '"scene": "cheerful"' in js[-1]
    r.set_chat_emotion("happy")
    assert '"scene": "voice_wake"' in js[-1]
    r.set_idle()
    assert r._motion_name == "chat_happy"


def test_speech_does_not_interrupt_checkin_or_game_feedback(cat_renderer, binding_controller):
    r, _, _ = cat_renderer
    for sid in ("checkin", "game_win", "game_draw"):
        assert binding_controller._live2d_scene_save(sid, {"motion": "cheerful"})["ok"]
        assert r.trigger_scene(sid)
        r.set_talking(True)
        r.set_talking(False)
        assert r._motion_name == sid


def test_think_model_hook_and_emotion_use_independent_bindings(cat_renderer, binding_controller):
    from types import SimpleNamespace
    from app.agents.runtime.brain_controller import BrainController

    r, js, _ = cat_renderer
    brain = SimpleNamespace(_pet_ref=SimpleNamespace(animator=r))
    c = binding_controller
    assert c._live2d_scene_save("chat_thinking", {"motion": "fed"})["ok"]
    BrainController._do_play_animation(brain, "think")
    assert r._motion_name == "chat_thinking"
    r.profile.actions["think"] = object()
    saved = c._live2d_action_save({"name": "想想", "hook": "think", "bundle": {"motion": "cheerful"}})
    assert saved["ok"]
    BrainController._do_play_animation(brain, "think")
    assert r._motion_name == "action:" + saved["id"] and '"scene": "cheerful"' in js[-1]
    BrainController._do_play_animation(brain, "emotion_think")
    assert r._motion_name == "chat_thinking" and '"scene": "fed"' in js[-1]
