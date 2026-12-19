"""桌宠动作关键帧。横轴是整段时长的比例，纵轴使用模型自身参数单位。"""
from __future__ import annotations

from app.infra.rendering.live2d_scene import CARE_SCENES, SceneBundle

# 连续动作与外观组合分开。超频猫猫把角度经过物理计算后传给 X2、Y2 和体 Z，
# 在最后一层混合这些输出，保留鼠标方向、发丝物理和原待机动作的参数基线。
_TIRED_BLINK = [(0, .85), (.22, .55), (.34, 0), (.46, 0), (.68, .65), (1, .9)]
_DOZE = [(0, 1), (.46, .72), (.58, 0), (.72, 0), (.81, 1), (1, .95)]
_CURVES = {
    "low_energy": {
        "ParamAngleY2": [(0, -3), (.42, -17), (.68, -13), (1, -7)],
        "ParamAngleZ": [(0, 0), (.5, -7), (1, -2)],
        "ParamEyeLOpen": _TIRED_BLINK, "ParamEyeROpen": _TIRED_BLINK,
    },
    "hungry": {
        "ParamAngleZ": [(0, 0), (.35, 13), (.72, 9), (1, 0)],
        "ParamAngleY2": [(0, -2), (.22, -9), (.55, 7), (1, 1)],
        "ParamMouthForm": [(0, 0), (.4, -.75), (.8, -.5), (1, 0)],
    },
    "fed": {
        "ParamAngleY2": [(0, 0), (.18, -11), (.38, 10), (.56, -4), (.74, 5), (1, 0)],
        "ParamAngleZ": [(0, 0), (.45, -7), (.85, 5), (1, 0)],
        "ParamMouthForm": [(0, 0), (.24, 1), (.85, 1), (1, .3)],
    },
    "voice_wake": {
        "ParamAngleY2": [(0, -5), (.2, 14), (.43, 5), (.72, 8), (1, 0)],
        "ParamAngleZ": [(0, 0), (.28, -8), (.65, 4), (1, 0)],
    },
    "thinking": {
        "ParamAngleZ": [(0, 0), (.37, 12), (.72, 8), (1, 10)],
        "ParamAngleY2": [(0, 0), (.4, 7), (1, 4)],
        "ParamEyeBallY": [(0, 0), (.25, .45), (1, .22)],
    },
    "cheerful": {
        "ParamAngleZ": [(0, 0), (.2, 11), (.5, -10), (.8, 7), (1, 0)],
        "ParamBodyZ1": [(0, 0), (.26, 6), (.56, -5), (.85, 3), (1, 0)],
        "ParamMouthForm": [(0, 0), (.2, .85), (.83, 1), (1, .4)],
    },
    "idle_lonely": {
        "ParamAngleY2": [(0, -2), (.22, -9), (.62, -17), (.81, 6), (1, -5)],
        "ParamEyeLOpen": _DOZE, "ParamEyeROpen": _DOZE,
    },
    "sleeping": {
        "ParamBreath": [(0, .1), (.43, .85), (1, .1)],
        "ParamAngleX2": [(0, -6), (.45, -5), (1, -6)],
        "ParamAngleY2": [(0, -14), (.45, -9), (1, -14)],
        "ParamAngleZ": [(0, -9), (.45, -7), (1, -9)],
        "ParamMouthOpenY": [(0, .02), (.43, .08), (1, .02)],
        "Param215": [(0, .2), (.43, .4), (1, .2)],
        "ParamEyeLOpen": [(0, 0)], "ParamEyeROpen": [(0, 0)],
    },
}
_DURATION = {"thinking": 1750, "idle_lonely": 6200, "sleeping": 4200}
ILLUSTRATIONS = {
    "low_energy": "猫爪揉眼", "hungry": "举起空碗", "fed": "捧杯喝一口",
    "voice_wake": "侧耳倾听", "thinking": "翻看星图", "cheerful": "摇动金铃",
    "idle_lonely": "挥动逗猫棒", "sleeping": "抱着猫枕入睡",
}
MOTION_SCENES = frozenset(ILLUSTRATIONS)
INCOMPATIBLE_OUTFITS = frozenset({"飞头", "飞头（无脖）", "前倾", "外套", "袖子"})


def conflicts(profile, items):
    """找出与新绘手臂或道具重叠的手势与衣装。"""
    gestures = profile.category("gesture")
    return sorted(name for name in set(items)
                  if name in INCOMPATIBLE_OUTFITS or (gestures and gestures.item(name)))


def state_motion(profile, scene: str, bundle: SceneBundle, *, preview=False, hold_ms=None,
                 active_items=()):
    """把场景编译为只影响当前画面的参数，不改外观选择或模型文件。"""
    trigger = scene
    chosen = bundle.motion if bundle.motion in ILLUSTRATIONS else ""
    scene = chosen or scene
    params = {}
    for category, selected in ((profile.emotion_category(), bundle.emotion),
                               (profile.hairstyle_category(), bundle.hairstyle)):
        if category and selected:
            item = category.item(selected)
            if item or selected in ("natural", "__default__"):
                params.update(dict.fromkeys(category.params(), 0))
                if item:
                    params.update(item.params)
    # 左右手势有共用的复位参数。先清零，再同时启用选中的手势。
    toggles = [profile.find_item(name) for name in bundle.toggles]
    for item in toggles:
        if item and item.category == "gesture":
            params.update(dict.fromkeys(profile.category(item.category).params(), 0))
            break
    for item in toggles:
        if item:
            params.update({k: v for k, v in item.params.items() if v or k not in params})

    curves = {}
    illustrated = False
    fallback = {}
    if profile.name == "超频猫猫":
        # 明确绑定的新动作临时收起冲突手势。只改帧末叠加层，不碰已保存的装扮。
        incompatible = conflicts(profile, [*bundle.toggles, *active_items])
        illustrated = scene in ILLUSTRATIONS and bundle.motion != "none" and (
            bool(chosen) or not incompatible)
        if chosen:
            for name in incompatible:
                item = profile.find_item(name)
                if item:
                    params.update(dict.fromkeys(item.params, 0))
        if illustrated:
            name = (CARE_SCENES[scene][2] if scene in CARE_SCENES else
                    {"thinking": "思考", "idle_lonely": "拿手机"}.get(scene))
            item = profile.find_item(name) if name else None
            if item:
                fallback = item.params
        curves = _CURVES[scene].copy() if scene in _CURVES and bundle.motion != "none" else {}
        if illustrated and scene == "thinking":
            # 翻页时从右向左读，结束后让鼠标跟踪接回视线。
            curves["ParamAngleY2"] = [(0, 0), (.32, -12), (.72, -9), (1, -6)]
            curves["ParamEyeBallY"] = [(0, 0), (.26, -.65), (.8, -.55), (1, 0)]
            curves["ParamEyeBallX"] = [(0, 0), (.32, .32), (.76, -.32), (1, 0)]
        if "ParamAngleZ" in curves:
            curves["Param221"] = curves["ParamAngleZ"]
        if trigger == "sleeping" or (illustrated and scene == "sleeping"):
            params.update(profile.sleep_params)
        if trigger == "sleeping" and (scene != "sleeping" or not illustrated):
            params.update(ParamEyeLOpen=0, ParamEyeROpen=0)
            for eye in ("ParamEyeLOpen", "ParamEyeROpen"):
                curves.pop(eye, None)
    default_ms = _DURATION.get(scene) or (CARE_SCENES[scene][3] if scene in CARE_SCENES else 2600)
    duration = hold_ms or bundle.hold_ms or default_ms
    return dict(scene=scene, params=params, curves=curves, illustrated=illustrated, fallback=fallback,
                duration=max(400, min(15000, int(duration))),
                persistent=not preview and (trigger in _DURATION or trigger == "dragging"),
                loop=not preview and trigger == "sleeping")
