"""控制台样式回归。"""

import re
from pathlib import Path


from tests.support.console import console_source
from tests.support.colors import _contrast_ratio


ROOT = Path(__file__).resolve().parents[2]


def test_console_accent_states_use_theme_bg_for_text():
    """控制台选中态是浅玫瑰底，白字压在上面看不清。

    底色用 var(--accent)，字色改成 var(--bg)：浅色主题是深底浅字，
    深色主题是浅底深字，两边都跟主题走。
    """
    html = console_source()
    assert (".pg-btns button.active{background:var(--accent);border-color:var(--accent);"
            "color:var(--bg);") in html
    assert (".set-toggle-grid .set-chip.on{background:var(--accent);border-color:var(--accent);"
            "color:var(--bg);") in html


def _strip_css_comments(css: str) -> str:
    """剥掉 CSS 注释。

    不剥的话，注释里残留的选择器会被当成真规则：规则删了、注释还留着，
    护栏就假绿。
    """
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


CONSOLE_STATIC = ROOT / "app/modules/console/static"


def _console_html() -> str:
    return console_source()


def _console_inline_css() -> str:
    """页面基础样式，不含后加载的主题与 companion 样式。"""
    return (CONSOLE_STATIC / "dashboard.css").read_text("utf-8")


def _companion_css() -> str:
    return (CONSOLE_STATIC / "companion.css").read_text("utf-8")


def _css_rule(css: str, selector: str) -> str:
    """取一条规则（含选择器）的原文；找不到返回空串。"""
    start = css.find(selector + "{")
    if start < 0:
        return ""
    end = css.find("}", start)
    return css[start:end + 1]


def _css_rule_by_prefix(css: str, prefix: str) -> str:
    """取「选择器以 prefix 开头」的第一条规则原文。

    选择器换行写的时候（比如焦点环那一串）按整串 find 不到，只能按前缀定位。
    """
    at = css.find(prefix)
    if at < 0:
        return ""
    start = css.find("{", at)
    end = css.find("}", start)
    return css[at:end + 1]


def _css_block(css: str, header: str) -> str:
    """取一个 @media 块（按花括号配对），含头部。"""
    start = css.index(header)
    open_at = css.index("{", start)
    depth = 0
    for index in range(open_at, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return css[start:index + 1]
    return css[start:]


def test_console_inline_root_does_not_redefine_theme_tokens():
    """内联 :root 只许留 theme.css 不提供的变量（当前只有 --skeleton-hi）。

    /static/theme.css 在内联 <style> 之后加载，同优先级下后者赢 ——
    内联里再写一遍令牌表里的键就是死代码：改了不生效，还让人以为改的是真源。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    inline = set(re.findall(r"(--[a-z0-9-]+)\s*:", _console_inline_css()))
    clash = sorted(v for v in inline if v.lstrip("-") in set(LIGHT) | set(DARK))
    assert not clash, f"内联 :root 又定义了令牌表的变量：{clash}"


def test_console_inline_root_keeps_skeleton_highlight():
    """--skeleton-hi 只有内联 :root 定义过，删了骨架屏渐变就成了空值。"""
    css = _console_inline_css()
    assert "--skeleton-hi" in css, "骨架屏高光色只有这里定义过，别删"
    assert "var(--skeleton-hi)" in css, "骨架屏渐变要用 --skeleton-hi"


def test_console_inline_root_has_no_dead_blue_variables():
    """内联 :root 里的旧蓝色时代变量全是死代码（被 theme.css / companion.css 覆盖）。"""
    head = _console_inline_css().replace(" ", "").lower()
    for dead in ("--bg:#f7f8fb", "--card:#ffffff", "--accent:#4d6bfe",
                 "--blue:#4d6bfe", "--text:#202635", "--shadow:0",
                 "--topbar-bg:rgba(255,255,255,.82)"):
        assert dead not in head, f"内联 :root 还留着死变量 {dead}"


def test_console_1100px_breakpoint_lives_in_companion_css():
    """1100px 断点要搬进 companion.css，且排在基础规则之后。

    内联 <style> 先加载、companion.css 后加载，同优先级下后者赢 ——
    断点留在内联里等于从来没生效过（.stats 一直是 4 列）。
    """
    raw = _companion_css()
    assert "@media(max-width:1100px)" in raw.replace(" ", ""), \
        "1100px 断点要搬进 companion.css"
    assert "@media(max-width:1100px)" not in _console_inline_css().replace(" ", ""), \
        "失效断点不能留在内联 <style> 里"
    assert raw.index(".stats{") < raw.index("@media(max-width:1100px)"), \
        "1100px 断点必须排在 .stats 基础规则之后，否则不生效"


def test_console_1100px_breakpoint_actually_changes_layout():
    """断点搬过来不能是空壳：至少要把概览卡从 4 列改成 2 列。"""
    block = _css_block(_companion_css(), "@media(max-width:1100px)")
    assert ".stats" in block and "repeat(2" in block, \
        f"1100px 断点里要把概览卡改成 2 列：{block}"


CONSOLE_TOKEN_RULES = (
    (".answer.error", ("var(--red-bg)", "var(--red)")),
    (".hint.warn", ("var(--red-bg)", "var(--red)")),
    (".hint.ok", ("var(--green-bg)", "var(--green)")),
    (".hint.amber", ("var(--amber-bg)", "var(--amber-d)")),
    (".error-banner", ("var(--red-bg)",)),
    (".bar-row .fill", ("var(--accent-lt)", "var(--accent)", "var(--bg)")),
    (".qtag.LOW", ("var(--red-bg)", "var(--red)")),
    (".qtag.MID", ("var(--amber-bg)", "var(--amber-d)")),
    (".qtag.HIGH", ("var(--green-bg)", "var(--green)")),
    (".danger h3", ("var(--red)",)),
    ("button.btn.danger-btn", ("var(--red-bg)", "var(--red)")),
    ("::-webkit-scrollbar-thumb", ("var(--border)",)),
    ("::-webkit-scrollbar-thumb:hover", ("var(--faint)",)),
)


def test_console_chrome_colors_use_theme_tokens():
    """控制台的 chrome 色值走令牌，不再写死旧蓝色时代的十六进制。"""
    css = _console_inline_css()
    for selector, tokens in CONSOLE_TOKEN_RULES:
        rule = _css_rule(css, selector)
        assert rule, f"没找到规则 {selector}"
        assert "#" not in rule, f"{selector} 还写死了十六进制色：{rule}"
        for token in tokens:
            assert token in rule, f"{selector} 没有用 {token}：{rule}"


def test_console_dark_overrides_do_not_pin_hardcoded_colors():
    """深色下不用再「修正」写死的语义色：规则走令牌后两个主题自动适配。"""
    css = _console_inline_css()
    for selector in (".answer.error", ".error-banner",
                     "button.btn.danger-btn", ".bar-row .fill"):
        rule = _css_rule(css, ':root[data-theme="dark"] ' + selector)
        assert not rule, f"深色下还钉着写死色值：{rule}"


def test_console_css_variables_all_have_a_source():
    """页面里用到的每个 var(--x) 都要有来源：令牌表 / companion.css / 内联兜底。

    变量没有来源时浏览器会当它不存在 —— 颜色直接变透明，界面看着像坏了。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    html, css = _console_html(), _companion_css()
    tokens = set(LIGHT) | set(DARK)
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    defined |= set(re.findall(r"(--[a-z0-9-]+)\s*:", _console_inline_css()))
    used = set(re.findall(r"var\(\s*(--[a-zA-Z0-9-]+)", html + css))
    # 自带兜底值的 var(--x, 兜底) 自己就能兜住
    with_fallback = set(re.findall(r"var\(\s*(--[a-zA-Z0-9-]+)\s*,", html + css))
    missing = sorted(v for v in used - with_fallback
                     if v.lstrip("-") not in tokens and v not in defined)
    assert not missing, f"这些 CSS 变量没有来源：{missing}"


def test_console_tinted_text_tokens_meet_contrast():
    """语义色文字压同族底色，两个主题都要 ≥ 4.5:1。

    --amber 压 --amber-bg 只有 4.46:1，正文不够，所以文字用更深的 --amber-d
    （令牌表里本来就有这一档，不用新增令牌）。
    """
    from app.core.qt.ui_theme import DARK, LIGHT

    for table in (LIGHT, DARK):
        for fg, bg in (("red", "red-bg"), ("green", "green-bg"),
                       ("amber-d", "amber-bg")):
            ratio = _contrast_ratio(table[fg], table[bg])
            assert ratio >= 4.5, (
                f"{fg} {table[fg]} 压 {bg} {table[bg]} 只有 {ratio:.2f}:1")


def test_inbox_button_aria_follows_unread_count():
    """收件箱按钮的 aria-label 要带未读数，没有未读时就是「打开收件箱」。"""
    html = _console_html()
    tag = re.search(r"<button[^>]*id=\"headerInboxBtn\"[^>]*>", html)
    assert tag, "顶栏收件箱按钮要有 id 才能被脚本定位"
    assert "aria-label" in tag.group(0), "收件箱按钮要有 aria-label"

    js = (CONSOLE_STATIC / "companion.js").read_text("utf-8")
    helper = js[js.index("function inboxCounts("):]
    helper = helper[: helper.index("\n}")]
    assert "headerInboxBtn" in helper, "未读数要同步到收件箱按钮上"
    assert "条未读" in helper, "aria-label 要写明还有多少条未读"


def test_console_drops_legacy_blue_focus_ring():
    """控制台里不能还留着旧蓝 #4d6bfe / rgba(77,107,254,...) 的焦点环与动画。"""
    for name, css in (("dashboard.html", _console_inline_css()),
                       ("companion.css", _companion_css())):
        # 注释里提一嘴旧色值不算残留，剥掉注释再查
        body = _strip_css_comments(css)
        assert "77,107,254" not in body, f"{name} 还留着旧蓝 rgba"
        for line in body.splitlines():
            if "#4d6bfe" in line:
                # 状态条语义色板是故意保留的（见下），其它地方不许再出现旧蓝
                assert ".cs-row .fill" in line, f"{name} 还有旧蓝色：{line.strip()}"


def test_console_focus_ring_meets_wcag_1411():
    """焦点环与相邻颜色的对比度要 ≥ 3:1（WCAG 1.4.11 非文本控件焦点指示）。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule_by_prefix(css, "button.btn:focus-visible,.chip:focus-visible")
    assert rule, "找不到控制台焦点环规则"
    assert "var(--accent)" in rule, "焦点环要跟主题走"
    for table in (LIGHT, DARK):
        ring = table["accent"]
        for neighbour in ("surface", "card", "border", "bg"):
            ratio = _contrast_ratio(ring, table[neighbour])
            assert ratio >= 3.0, (
                f"焦点环 {ring} 压 {neighbour} {table[neighbour]} 只有 {ratio:.2f}:1")


def test_console_danger_hover_uses_token_and_meets_contrast():
    """危险小按钮的悬停态要跟主题走，两个主题都要 ≥ 4.5:1。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule(css, ".set-mini.danger:hover")
    assert rule, "找不到危险小按钮的悬停规则"
    assert "var(--red)" in rule, "危险悬停态要写令牌名"
    assert "#b42318" not in rule
    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["red"], table["red-bg"])
        assert ratio >= 4.5, (
            f"危险悬停文字 {table['red']} 压 {table['red-bg']} 只有 {ratio:.2f}:1")


def test_console_amber_tag_uses_readable_amber():
    """琥珀标签用 --amber-d：--amber 压 --amber-bg 只有 4.46:1，正文不够。"""
    from app.core.qt.ui_theme import DARK, LIGHT

    css = _console_inline_css()
    rule = _css_rule(css, ".mini-tag.est")
    assert rule, "找不到琥珀小标签规则"
    assert "var(--amber-d)" in rule, "琥珀标签要用 --amber-d"
    for table in (LIGHT, DARK):
        ratio = _contrast_ratio(table["amber-d"], table["amber-bg"])
        assert ratio >= 4.5, (
            f"琥珀标签 {table['amber-d']} 压 {table['amber-bg']} 只有 {ratio:.2f}:1")
