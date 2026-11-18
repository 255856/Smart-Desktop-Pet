"""邮件前端回归。"""

import re
from pathlib import Path




ROOT = Path(__file__).resolve().parents[2]


def _mail_js() -> str:
    return (ROOT / "app/modules/console/static/mail.js").read_text("utf-8")


def _mail_handler(js: str, start: str, end: str) -> str:
    """截 mail.js 里两个标记之间的代码段。"""
    begin = js.index(start)
    stop = js.index(end, begin)
    return js[begin:stop]


def test_mail_errors_reach_the_visible_status_bar():
    """邮件加载失败时，错误要落到顶栏可见的 #mailStatus。

    之前 mailNotice 的默认落点是 mailAccountResult，而那个元素在默认隐藏的
    #mailAccountPanel 里：邮箱已连接时错误完全看不见，用户只看到列表空着，
    分不清是同步失败还是真没信。
    """
    js = _mail_js()
    assert 'mailNotice(message,target="mailStatus")' in js, \
        "错误默认要写到顶栏可见的 #mailStatus"
    assert 'mailNotice(message,target="mailAccountResult")' not in js, \
        "默认落点还是隐藏的账号面板"


def test_mail_load_failure_uses_the_default_visible_landing_point():
    """loadMail 的兜底提示走默认落点（顶栏），别再指定隐藏面板。"""
    js = _mail_js()
    block = _mail_handler(js, "async function loadMail()", "function mailState(")
    calls = re.findall(r"mailNotice\(([^;]*)\);", block)
    assert calls, "loadMail 里没有提示调用"
    for call in calls:
        assert '"mailAccountResult"' not in call, \
            "加载失败的错误要上顶栏，不能落进隐藏的账号面板：%s" % call


def test_mail_sync_failure_lands_on_the_visible_status_bar():
    """顶栏「同步」按钮的失败提示也要留在顶栏。"""
    js = _mail_js()
    block = _mail_handler(js, 'document.getElementById("mailSync")',
                          'document.getElementById("mailDisconnect")')
    calls = re.findall(r"mailNotice\(([^;]*)\);", block)
    assert calls, "同步按钮的提示调用没找到"
    for call in calls:
        assert '"mailAccountResult"' not in call, \
            "同步失败要上顶栏，不能落进隐藏的账号面板：%s" % call


def test_mail_account_prompts_keep_the_account_panel_landing_point():
    """账号面板里的提示留在面板自己的落点上（显式传 mailAccountResult）。

    面板提示跟着默认落点跑到顶栏，等于把「连接已保存」「正在测试登录」这类
    上下文消息说到了不相干的地方。
    """
    js = _mail_js()
    handlers = (
        ("保存连接", "accountForm.onsubmit", 'document.getElementById("mailTest")'),
        ("测试收发登录", 'document.getElementById("mailTest")',
         'document.getElementById("mailSync")'),
        ("断开邮箱", 'document.getElementById("mailDisconnect")',
         'document.getElementById("mailFolder")'),
    )
    for name, start, end in handlers:
        block = _mail_handler(js, start, end)
        calls = re.findall(r"mailNotice\(([^;]*)\);", block)
        assert calls, "%s 的提示调用没找到（源结构变了？）" % name
        for call in calls:
            assert '"mailAccountResult"' in call, \
                "%s 的提示要用显式落点 mailAccountResult：%s" % (name, call)


def test_mail_status_recovers_after_a_failed_load():
    """错误写上顶栏后，下一次成功加载要能回到同步状态（错误态清掉）。

    只把错误写进去不够：恢复后「最近同步 …」不能继续顶着红色。
    """
    js = _mail_js()
    block = _mail_handler(js, "async function loadMail()", "function mailState(")
    toggles = re.findall(r'classList\.toggle\("warn",\s*([^)]*)\)', block)
    assert toggles, "loadMail 没有重置顶栏的错误态"
    assert any("status.error" in t for t in toggles), \
        "顶栏错误态要由 status.error 决定，否则成功加载后错误色会一直挂着"


def test_mail_status_error_stands_out_in_the_top_bar():
    """顶栏的错误提示要看得出来：单独一条样式，且用 CSS 变量。"""
    css = (ROOT / "app/modules/console/static/companion.css").read_text("utf-8")
    rules = re.findall(r"#mailStatus[^{}]*\.warn[^{}]*\{([^{}]*)\}", css)
    assert rules, "顶栏状态没有错误态样式，错误写上去了也看不出来"
    for body in rules:
        assert "var(--" in body, "错误态样式要用 CSS 变量：%s" % body
        assert not re.search(r"#[0-9a-fA-F]{3,8}", body), \
            "错误态样式不能写死色值：%s" % body


def test_mail_visible_errors_are_wrapped_in_chinese():
    """可见文案不能直接甩原始 message：那是英文原文或裸 API 路径。

    公共 api() 抛的是「路径 + 状态码」（dashboard.html 的 api()），
    网络层失败抛的是浏览器原文 Failed to fetch —— 这两个字符串改前写在
    隐藏面板里没人看见，落到顶栏后必须先包成中文。
    """
    js = _mail_js()
    assert "function mailErrorText(" in js, "缺少中文错误包装函数"
    start = js.index("function mailErrorText(")
    end = js.index("\nfunction ", start + 10)
    helper = js[start:end]
    assert "无法连接本机邮件服务" in helper, "网络层失败要给中文说法"
    assert "HTTP " in helper, "HTTP 失败要保留状态码"
    assert re.search(r"api\\?/", helper), "裸 API 路径要识别出来，不能原样显示"
    outside = js[:start] + js[end:]
    for match in re.finditer(r"(?<![\w.])(?:e|error)\.message\b", outside):
        raise AssertionError("可见文案里还有原始 message：%s" % match.group(0))


def test_mail_read_status_notice_is_not_overwritten_immediately():
    """已读状态没保存成功的提示要写在同步状态之后，否则写完就被覆盖。"""
    js = _mail_js()
    block = _mail_handler(js, "async function openMail(", "function mailboxAddress(")
    notice_at = block.find("mailNotice(readNotice)")
    sync_at = block.find("await loadMail();")
    assert notice_at >= 0, "没找到已读状态提示的落点"
    assert sync_at >= 0, "没找到同步状态刷新"
    assert notice_at > sync_at, "提示要写在同步状态之后，否则会被立刻覆盖"


def test_mail_notice_is_not_silent_when_the_target_is_missing():
    """落点元素缺失要出声：静默吞掉比抛错更难排查。"""
    js = _mail_js()
    block = _mail_handler(js, "function mailNotice(", "function mailErrorText(")
    assert "console.warn" in block, "落点元素缺失时要 console.warn，不能静默 return"


def test_mail_error_text_never_leaks_server_english():
    """服务端英文原文（Internal Server Error）不能直接甩给用户。

    公共 api() 抛的是「路径 + 状态码」，邮件请求失败还会带上服务端原文 ——
    原样拼进顶栏就是「邮件同步失败：Internal Server Error」，用户看不懂。
    """
    js = _mail_js()
    helper = _mail_handler(js, "function mailErrorText(", "\nfunction ")
    assert "详情见服务端日志" in helper, "拿不到可读信息时要给中文兜底"
    assert not re.search(r"return[^;]*\braw\b", helper), \
        "分支不能直接返回未经处理的 raw（那是服务端英文原文）"
    assert "\\u4e00" in helper or re.search("[\u4e00-\u9fff]", helper), \
        "要先筛出中文原文再拼给用户，英文原文要过滤掉"
    assert len(re.findall(r"return ", helper)) >= 3, \
        "三个失败分支都要有中文说法"


def test_mail_read_notice_survives_outer_failure():
    """已读没保存成功的提示不能被外层 catch 吞掉。

    外层 catch 报的是详情区错误（取信失败），已读提示走顶栏 —— 两件事都该告诉
    用户，所以提示放在 finally 里。
    """
    js = _mail_js()
    block = _mail_handler(js, "async function openMail(", "function mailboxAddress")
    finally_at = block.find("finally{")
    assert finally_at >= 0, "已读提示要放在 finally 里，外层失败时才不会被吞掉"
    assert block.find("mailNotice(readNotice)") > finally_at, \
        "已读提示要写在 finally 里"
