"""只使用临时数据库、模拟 SMTP 和可控的窗口适配器。"""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from langgraph.prebuilt.tool_node import ToolCallRequest

from app.agents.prompting.hallucination_guard import RiskyToolConfirm
from app.agents.prompting.intent import detect_action_intent
from app.agents.runtime.events import RunContext, current_run_context
from app.agents.runtime.langchain_agent import _internal_tool_to_langchain
from app.agents.runtime.request_budget import RequestBudget
from app.agents.tools import build_default_tools
from app.agents.tools._click import click_loop
from app.agents.tools._mail import contact_addresses
from app.modules.mail.service import MailService
from app.modules.mail.content import parse_message, reply_target
from app.modules.notifications.repository import NotificationStore
from tests.support.mail import mail_bytes


def memory(*facts):
    return SimpleNamespace(search=lambda *args, **kwargs: [{"text": fact} for fact in facts])


def test_contact_requires_direct_association_and_handles_ambiguity():
    cards = memory("我朋友小明的邮箱是 ming@example.com。", "小明让我找小红，邮箱是 hong@example.com",
                   "王小明的邮箱是 wang@example.com", "小明 邮箱：ming@example.com", "小明 <work@example.org>")
    assert contact_addresses(cards, "小明") == ["ming@example.com", "work@example.org"]
    assert not contact_addresses(cards, "小李")
    assert contact_addresses(None, "m@example.com") == ["m@example.com"]
    with pytest.raises(ValueError):
        reply_target({"reply_to": "a@example.com,b@example.com", "subject": "test"})


@pytest.mark.parametrize("text,intent", [
    ("给小明发一封邮件，说明天会到", "mail"), ("回复小明昨天的邮件", "mail"),
    ("帮我在电脑上连续点击屏幕10次", "mouse_click"), ("不要连点", None),
    ("记住，小明的邮箱是 ming@example.org", "remember_fact"), ("明天提醒我给小明发邮件", "add_reminder")
])
def test_user_intents(text, intent):
    assert detect_action_intent(text) == intent


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr("app.modules.mail.service.protect", lambda data, **kwargs: data)
    store = NotificationStore(tmp_path / "notifications.db")
    mailbox = MailService(tmp_path, store)
    mailbox.save({"address": "me@example.org", "password": "test", "provider": "qq"})
    config = mailbox.status()["account"]
    metadata = parse_message(mail_bytes("明天开会", "不得交给模型的原始正文"))
    with mailbox.connection() as conn:
        conn.execute("INSERT INTO messages(id,account,metadata,subject_search,sender_search) VALUES(?,?,?,?,?)",
                     ("original", config["id"], json.dumps(metadata), metadata["subject"], metadata["sender"]))
    sent, shown = [], []
    class Smtp:
        def send_message(self, msg, **kwargs):
            sent.append(msg)
            return {}

        def close(self):
            pass
    monkeypatch.setattr(MailService, "smtp", lambda *args: Smtp())
    monkeypatch.setattr(MailService, "imap", lambda *args: pytest.fail("不应访问真实 IMAP"))
    reg = build_default_tools(state=None, reminders=None, memory=memory(
        "小明的邮箱是 ming@example.org", "小王的邮箱是 friend@example.com"), data_dir=tmp_path)
    ctx = RunContext("new", "new", "test", RequestBudget())
    ctrl = RiskyToolConfirm()
    from app.infra.desktop_plan import DesktopTaskChoice
    ctrl.on_blocked(lambda cid, name, args: shown.append((name, args)) or (
        DesktopTaskChoice() if cid == "scope" else cid != "reject"))
    gate = ctrl.as_middleware()

    async def invoke(name, args, cid, context):
        token = current_run_context.set(context)
        try:
            tool = _internal_tool_to_langchain(reg._tools[name], reg)
            req = ToolCallRequest(tool=tool, tool_call={"type": "tool_call", "id": cid, "name": name,
                                                       "args": args}, state={}, runtime=None)
            async def run(request):
                return await tool.ainvoke(request.tool_call)
            reply = await gate.awrap_tool_call(req, run)
            return reply.artifact or json.loads(reply.content)
        finally:
            current_run_context.reset(token)

    def call(name, args, cid, context=ctx):
        return asyncio.run(invoke(name, args, cid, context))
    return call, sent, shown, reg, mailbox


def test_literal_address_must_come_from_user(chat):
    from app.agents.prompting.intent import current_user_text
    call, sent, shown, _, _ = chat
    token = current_user_text.set("给 m@example.org 发邮件")
    try:
        assert call("lookup_email", {"contact": "bot@example.org"}, "fake")["status"] == "denied"
        assert call("lookup_email", {"contact": "m@example.org"}, "real")["status"] == "ok"
    finally:
        current_user_text.reset(token)
    assert not shown and not sent


@pytest.mark.parametrize("mode", ["allow", "change", "cancel", "unknown", "reject"])
def test_recycle_needs_its_own_approval_and_stops_after_one_attempt(chat, tmp_path, monkeypatch, mode):
    from app.agents.prompting.intent import current_user_text
    from app.agents.tools import _filesearch
    from app.infra import windows_recycle
    from app.core.execution_context import current_request_cancel
    from app.agents.runtime.events import current_recycle_target
    call, _, shown, reg, _ = chat
    path = tmp_path / "测试.txt"
    path.write_text("test")
    monkeypatch.setattr(_filesearch, "safe_roots", lambda: [tmp_path])
    attempts = []
    def move(p, check):
        assert p == path and check()
        attempts.append(p)
        if mode == "unknown":
            p.rename(tmp_path / "changed.txt")
            return False
        return True
    monkeypatch.setattr(windows_recycle, "move_to_bin", move)
    args = {"path": str(path)}
    token = current_user_text.set("不要删除这个文件")
    cancel = current_request_cancel.set(lambda: mode == "cancel" and bool(shown))
    try:
        assert reg.execute("recycle_file", args).status == "denied"
        assert call("recycle_file", args, "negative")["status"] == "blocked"
        current_user_text.set("请把桌面上的测试.txt文件删了")
        bg = RunContext("bg", "bg", "bg", RequestBudget(), origin="background")
        assert call("recycle_file", args, "bg", bg)["status"] == "blocked"
        assert call("run_script", {"script_path": "test.py"}, "script")["status"] == "blocked"
        assert call("create_file", {"path": str(path), "content": "test"}, "write")["status"] == "blocked"
        assert not shown
        if mode == "change":
            from app.agents.tools._recycle import Target
            original = Target.matches
            def changed(self):
                assert current_recycle_target.get() == self
                path.write_text("changed")
                return original(self)
            monkeypatch.setattr(Target, "matches", changed)
        first = call("recycle_file", args, mode)
        assert first["status"] == {"allow": "ok", "change": "denied", "cancel": "cancelled",
                                   "unknown": "unknown", "reject": "rejected"}[mode]
        if mode in {"allow", "unknown"}:
            assert call("recycle_file", args, "again")["status"] == "blocked"
            assert attempts == [path]
        else:
            assert not attempts and path.exists()
        assert len(shown) == 1
    finally:
        current_request_cancel.reset(cancel)
        current_user_text.reset(token)


def test_address_from_user_statement_and_immediate_followup(chat):
    from app.agents.prompting.intent import current_user_text, previous_user_text
    call, sent, shown, *_ = chat
    statement = "小林的邮箱是lin@example.org"
    user = current_user_text.set(statement)
    previous = previous_user_text.set("")
    try:
        assert call("lookup_email", {"contact": "小林"}, "given")["status"] == "ok"
        previous_user_text.set(statement)
        current_user_text.set("给她发一封邮件，打个招呼")
        for n, label in enumerate(("小林", "她", "lin@example.org")):
            lookup = call("lookup_email", {"contact": label}, f"prior{n}")
            assert json.loads(lookup["content"])["recipient"] == "lin@example.org"
        for n, prior in enumerate(("", "转发正文：" + statement, statement + "，或者 xx@example.org")):
            previous_user_text.set(prior)
            assert call("lookup_email", {"contact": "lin@example.org"}, f"bad{n}")["status"] == "denied"
        previous_user_text.set(statement)
        current_user_text.set("给小王发封信")
        assert call("lookup_email", {"contact": "lin@example.org"}, "different")["status"] == "denied"
    finally:
        current_user_text.reset(user)
        previous_user_text.reset(previous)
    assert not sent and not shown


def test_denied_lookup_only_recovers_after_verified_send():
    from app.agents.runtime.events import AgentEvent
    from app.agents.runtime.outcomes import reduce_run_outcome
    ctx = RunContext("r", "r", "test", RequestBudget())
    pair = {"sender": "me@example.org", "recipient": "lin@example.org"}
    events = [
        AgentEvent("tool", "r", dict(tool_name="lookup_email", status="denied", error_code="unverified_address",
                                    args=json.dumps({"contact": pair["recipient"]}))),
        AgentEvent("tool", "r", dict(tool_name="lookup_email", status="ok", content=json.dumps(pair))),
        AgentEvent("tool", "r", dict(tool_name="send_email", status="ok", args=json.dumps(pair))),
    ]
    outcome = reduce_run_outcome(ctx, events)
    assert outcome.status == "success" and len(outcome.tool_results) == 3
    assert reduce_run_outcome(ctx, events[:2]).status == "blocked_by_policy"
    events[-1].payload["args"] = dict(pair, recipient="other@example.org")
    assert reduce_run_outcome(ctx, events).status == "blocked_by_policy"
    events[-1].payload["status"] = "rejected"
    assert reduce_run_outcome(ctx, events).status == "rejected_by_user"


def test_desktop_control_requires_frozen_scope_and_explicit_confirm(chat, monkeypatch):
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window, current_plan
    call, _, shown, reg, _ = chat
    args = {"steps": [{"window": "演示窗口", "action": "observe"}]}
    scope = {"演示窗口": Window(10, 101, "演示窗口", "demo.exe", 1)}
    seen = []
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: scope)
    def execute(steps, frozen, cancelled):
        assert current_plan.get().scope == frozen == scope
        seen.append(steps)
        return ["测试控件"]
    monkeypatch.setattr(windows_desktop, "execute", execute)
    assert reg.execute("desktop_control", args).status == "denied"
    background = RunContext("other", "other", "test", RequestBudget(), origin="background")
    assert call("desktop_control", args, "auto", background)["status"] == "blocked"
    assert not shown
    assert call("desktop_control", args, "reject")["status"] == "rejected"
    assert not seen
    assert call("desktop_control", args, "approved")["status"] == "ok"
    assert seen == [args["steps"]] and current_plan.get() is None


def test_desktop_no_editor_prevents_guessing_without_new_confirmation(chat, monkeypatch):
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window, bind
    call, _, shown, _, _ = chat
    windows = [Window(1, 11, "练习窗口", "demo.exe", 1), Window(2, 22, "笔记窗口", "notes.exe", 1)]
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, windows, 1))
    def execute(steps, frozen, cancelled):
        return [{"输入框候选数": 0}] if steps[0]["action"] == "observe" else ["已操作"]
    monkeypatch.setattr(windows_desktop, "execute", execute)
    def invoke(cid, action, window="练习窗口", **kwargs):
        return call("desktop_control", {"steps": [dict(window=window, action=action, **kwargs)]}, cid)
    assert invoke("observe", "observe")["status"] == "ok"
    failed = invoke("guess", "input", "当前窗口", target="输入", text="测试正文")
    assert failed["status"] == "error" and "输入框" in failed["message"]
    assert "测试正文" not in str(failed) and len(shown) == 1
    assert invoke("risk", "click", target="发送")["status"] == "blocked"
    assert invoke("other", "input", "笔记窗口", target="笔记", text="正文")["status"] == "ok"
    assert invoke("navigate", "click", target="开始")["status"] == "ok"
    assert invoke("edit", "input", target="备注", text="内容")["status"] == "ok"
    assert len(shown) == 4


@pytest.mark.parametrize("scenario", ["input", "followup", "calculator", "launch", "edge", "open_calc"])
def test_desktop_tool_visible_for_input_request_and_short_followup(chat, monkeypatch, scenario):
    """验证模型最终拿到的工具，包含聊天窗口实际注入的动态信息。"""
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.agents.prompting.prompt_layer import inject_dynamic_context, DYNAMIC_CONTEXT_HEADER
    from app.core.configuration.config import LLMConfig
    from app.infra import windows_desktop

    _, _, _, reg, _ = chat
    offered, events = [], []
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: pytest.fail("只检查工具可见性"))

    class InspectModel(BaseChatModel):
        @property
        def _llm_type(self):
            return "check-visible-tools"

        def bind_tools(self, tools, **kwargs):
            offered.append({tool.name for tool in tools})
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="请先说明要输入的文字。"))])

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: InspectModel())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), reg, "测试", thread_id="desktop-turn",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    dialog = [{"role": "user", "content": "我给你开发了一个控制屏幕，能够点击的工具，你试一下在微信上当前输入框输入一些内容然后发送"}]
    if scenario == "calculator":
        dialog = [{"role": "user", "content": "用计算器算一下 23+15，把结果填入记事本。"}]
    elif scenario == "edge":
        dialog = [{"role": "user", "content": "打开桌面的edge浏览器，在输入框输入“什么是agent？”进行搜索"}]
    elif scenario == "open_calc":
        dialog = [{"role": "user", "content": "帮我打开计数器，并且计算1300加14等于多少"}]
    elif scenario == "launch":
        dialog = [{"role": "user", "content": "打开记事本，识别窗口的输入框"}]
    elif scenario == "followup":
        dialog.extend([{"role": "assistant", "content": "没有操作屏幕的工具。"},
                       {"role": "user", "content": "你在仔细找一下"}])
    try:
        agent.run_sync_streaming(inject_dynamic_context(dialog, context=DYNAMIC_CONTEXT_HEADER + "\n天气"),
                                 on_event=events.append)
        assert offered and all("desktop_control" in names and "web_search" not in names for names in offered)
        assert all(("open_app" in names) == (scenario in ("launch", "open_calc")) for names in offered)
        assert all(not names.intersection({"click_mouse", "calculate"}) for names in offered)
        assert events[-1].payload["status"] == "chat"
        assert not any(event.kind in ("tool", "confirmation") for event in events)
    finally:
        agent.close()


@pytest.mark.parametrize("scenario", [
    "cross_app", "guess_input", "no_target", "send", "current_input", "read_only", "input_then_observe",
    "retry_ok", "retry_window", "retry_expected", "retry_skipped_tail", "retry_identical"])
def test_desktop_chat_observation_and_follow_up(chat, monkeypatch, scenario):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import LLMConfig
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window, bind
    from app.ui.chat_window.confirm_dialog import confirmation_text

    _, _, _, reg, _ = chat
    confirmations, events, ran = [], [], []
    windows = [Window(1, 11, "练习窗口", "demo.exe", 1), Window(2, 22, "笔记窗口", "notes.exe", 1)]
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, windows, 1))

    def execute(steps, frozen, cancelled):
        ran.append(steps)
        if scenario.startswith("retry_") and len(ran) == 1:
            from app.infra.desktop_plan import Replan
            raise Replan({"界面数据": [{"名称": "开始测试"}]})
        if steps[0]["action"] == "observe":
            if scenario != "cross_app":
                return [{"识别方式": "OCR", "输入框候选数": 0,
                         "界面数据": [{"类型": "文字定位", "名称": "屏幕上的无关内容"}]}]
            return [{"界面数据": [{"类型": "按钮", "名称": "开始测试"}]}]
        return ["已核对输入内容" if s["action"] == "input" else "已核对预期结果" for s in steps]
    monkeypatch.setattr(windows_desktop, "execute", execute)

    class Planner(BaseChatModel):
        @property
        def _llm_type(self):
            return "desktop-fixture"

        def bind_tools(self, tools, **kwargs):
            assert "desktop_control" in {tool.name for tool in tools}
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            results = [m for m in messages if isinstance(m, ToolMessage)]
            steps = []
            if scenario.startswith("retry_") and len(results) < 2:
                steps = [{"window": "练习窗口", "action": "click", "target": "开始", "expect": "完成"},
                         {"window": "笔记窗口", "action": "input", "target": "备注", "text": "已完成"}]
                if results and scenario != "retry_identical":
                    steps[0]["target"] = "开始测试"
                    if scenario == "retry_window":
                        steps[0]["window"] = "笔记窗口"
                    elif scenario == "retry_expected":
                        steps[0]["expect"] = "其他"
                    elif scenario == "retry_skipped_tail":
                        steps.pop()
            elif not results and scenario == "input_then_observe":
                steps = [{"window": "笔记窗口", "action": "input", "target": "备注", "text": "已完成"}]
            elif not results or (len(results) == 1 and scenario == "input_then_observe"):
                steps = [{"window": "练习窗口", "action": "observe"}]
            elif len(results) == 1 and scenario == "cross_app":
                name = json.loads(results[0].content)["步骤结果"][0]["界面数据"][0]["名称"]
                steps = [{"window": "练习窗口", "action": "click", "target": name, "expect": "完成"},
                         {"window": "笔记窗口", "action": "input", "target": "备注", "text": "已完成"}]
            elif len(results) == 1 and scenario == "guess_input":
                steps = [{"window": "练习窗口", "action": "input", "target": "输入", "text": "草稿内容"}]
            elif len(results) == 1 and scenario == "no_target":
                steps = [{"window": "练习窗口", "action": "input", "text": "草稿内容"}]
            elif len(results) == 1 and scenario == "send":
                steps = [{"window": "练习窗口", "action": "click", "target": "发送"}]
            calls = [dict(id=f"step{len(results)}", name="desktop_control", args={"steps": steps})] if steps else []
            reply = "输入框也能碰到。" if scenario == "current_input" else "已核对结果。"
            if scenario == "cross_app":
                reply = "已经填好了。[错误—标签只能是那些]\n\n标签选 ."
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="" if calls else reply, tool_calls=calls))])

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Planner())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), reg, "测试", thread_id="test-desktop",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    agent.on_confirm_needed(lambda cid, name, args: confirmations.append(confirmation_text(name, args)) or True)
    try:
        goal = {"current_input": "在练习窗口当前输入框输入一些内容然后发送",
                "input_then_observe": "在笔记输入框里输入已完成，然后查看练习窗口",
                "read_only": "查看练习窗口有哪些输入框"}.get(
                    scenario, "找一下练习程序的开始测试按钮，点击后在笔记输入框里输入内容「已完成」")
        agent.run_sync_streaming([{"role": "user", "content": goal}], on_event=events.append)
        end = events[-1].payload
        if scenario.startswith("retry_"):
            recovered = [e.payload.get("recovers_call_id") for e in events if e.kind == "tool"]
            if scenario == "retry_identical":
                assert len(ran) == len(confirmations) == 1 and "原样" in end["text"]
            elif scenario == "retry_ok":
                assert recovered == [None, "step0"] and end["status"] == "success", end
            else:
                assert recovered == [None, None] and end["status"] == "partial", end
                assert "未找到原目标" in end["text"]
        elif scenario == "input_then_observe":
            assert end["status"] == "success" and end["text"] == "已核对结果。"
            assert len(confirmations) == len(ran) == 2
        elif scenario == "cross_app":
            assert end["status"] == "success"
            assert end["text"] == "已经填好了。"
            assert not any("标签只能" in e.payload.get("text", "") for e in events if e.kind == "text")
            assert len(confirmations) == len(ran) == 2
            assert ran[1][0]["target"] == "开始测试"
            assert "demo.exe" in confirmations[0] and "notes.exe" in confirmations[1]
        else:
            assert len(confirmations) == len(ran) == 1
            expected, reason = {
                "send": ("blocked_by_policy", "外发"), "guess_input": ("partial", "输入框"),
                "no_target": ("partial", "目标"), "current_input": ("partial", "未找到"),
                "read_only": ("success", "已核对结果"),
            }[scenario]
            assert end["status"] == expected and reason in end["text"], end
            assert "草稿内容" not in str(end) and "屏幕上的无关内容" not in end["text"]
            assert "能碰到" not in end["text"]
            if scenario == "current_input":
                assert not any("能碰到" in e.payload.get("text", "") for e in events if e.kind == "text")
    finally:
        agent.close()


def test_input_reply_keeps_literal_text_and_links():
    from app.agents.prompting.reply_guard import checked_input_reply
    literal = "[说明—标签只能用蓝色]"
    assert checked_input_reply(literal, "填入" + literal) == literal
    link = "填好了，参考[链接](example.org)"
    assert checked_input_reply(link, "") == link


def test_contact_send_reject_repeat_and_wrong_target(chat):
    call, sent, shown, reg, box = chat
    found = call("lookup_email", {"contact": "小明"}, "lookup")
    assert found["status"] == "ok", found
    draft = {**json.loads(found["content"]), "subject": "见面", "body": "明天见"}
    assert reg.execute("send_email", draft).status == "denied"
    assert call("send_email", {**draft, "recipient": "fake@example.org"}, "fake")["status"] == "blocked"
    assert not shown
    assert call("send_email", {**draft, "__confirmed": True}, "reject")["status"] == "rejected"
    assert not sent
    assert call("send_email", draft, "send")["status"] == "ok"
    assert call("send_email", draft, "retry")["status"] == "ok"
    assert len(sent) == box.list(folder="outbox")["total"] == 1
    assert sent[0]["To"] == "ming@example.org"
    assert all(name == "send_email" and args == draft for name, args in shown)


@pytest.mark.parametrize("followup", [False, True])
def test_chat_round_trip_uses_memory_result_and_requires_ui(chat, monkeypatch, followup):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import LLMConfig

    _, sent, _, reg, _ = chat
    offered, confirmations, events = [], [], []

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return "mail-fixture"

        def bind_tools(self, tools, **kwargs):
            offered.append({tool.name for tool in tools})
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            results = [m for m in messages if isinstance(m, ToolMessage)]
            if not results:
                calls = [dict(id="contact", name="lookup_email", args={"contact": "她" if followup else "小明"})]
            elif len(results) == 1:
                target = json.loads(results[0].content)
                calls = [dict(id="draft", name="send_email", args={**target, "subject": "见面", "body": "明天见"})]
            else:
                calls = []
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="" if calls else "邮件已发送，对方已经收到啦！", tool_calls=calls))])

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), reg, "测试", thread_id="test-mail",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    agent.on_confirm_needed(lambda cid, name, args: confirmations.append((name, args)) or True)
    try:
        dialog = [{"role": "user", "content": "给小明发封邮件，说明天见"}]
        if followup:
            from app.agents.prompting.prompt_layer import inject_dynamic_context, DYNAMIC_CONTEXT_HEADER
            dialog = [{"role": "user", "content": "小林的邮箱是lin@example.org"},
                      {"role": "assistant", "content": "记住了。"},
                      {"role": "user", "content": "给她发一封邮件，说明天见"}]
            dialog = inject_dynamic_context(dialog, context=DYNAMIC_CONTEXT_HEADER + "\n[当前时间:12:30]")
        agent.run_sync_streaming(dialog, on_event=events.append)
        assert [ev.payload["tool_name"] for ev in events if ev.kind == "tool"] == ["lookup_email", "send_email"]
        assert events[-1].payload["status"] == "success"
        assert "发件服务器" in events[-1].payload["text"]
        assert all("已经收到" not in e.payload.get("text", "") for e in events)
        assert offered and all({"lookup_email", "search_mail", "send_email"} <= names for names in offered)
        assert len(confirmations) == len(sent) == 1
        assert confirmations[0][1]["recipient"] == sent[0]["To"] == ("lin@example.org" if followup else "ming@example.org")
    finally:
        agent.close()


def test_reply_to_original_without_body_download(chat):
    call, sent, _, _, _ = chat
    by_name = call("search_mail", {"query": "小王"}, "by-name")
    assert json.loads(by_name["content"])["items"][0]["reply_id"] == "original"
    found = call("search_mail", {"query": "开会"}, "search")
    assert "不得交给模型" not in found["content"]
    data = json.loads(found["content"])
    row = data["items"][0]
    draft = dict(sender=data["sender"], recipient=row["recipient"], subject=row["reply_subject"],
                 body="收到", reply_id=row["reply_id"])
    assert call("send_email", {**draft, "subject": "其他"}, "wrong")["status"] == "blocked"
    assert call("send_email", draft, "reply")["status"] == "ok"
    assert sent[0]["To"] == "reply@example.com"
    assert sent[0]["In-Reply-To"] == "<original@example.com>"
    assert sent[0]["Subject"] == "Re: 明天开会"


def test_switch_account_after_lookup_and_background_are_blocked(chat):
    call, sent, shown, _, box = chat
    background = RunContext("bg", "bg", "test", RequestBudget(), origin="background")
    assert call("search_mail", {"query": ""}, "no", background)["status"] == "blocked"
    assert call("click_mouse", {"count": 2}, "no-click", background)["status"] == "blocked"
    assert not shown
    found = call("lookup_email", {"contact": "小明"}, "lookup")
    draft = {**json.loads(found["content"]), "subject": "主题", "body": "正文"}
    box.save({"address": "other@example.com", "provider": "qq", "password": "test"})
    assert call("send_email", draft, "changed")["status"] == "error"
    assert not sent


def test_shared_send_lease_blocks_other_process_account_changes(chat, monkeypatch):
    _, _, _, _, box = chat
    second = MailService(box.path.parent, box.notifications)
    release, started = threading.Event(), threading.Event()
    class Slow:
        def send_message(self, *args, **kwargs):
            started.set()
            release.wait(3)
            return {}

        def close(self):
            pass

    monkeypatch.setattr(box, "smtp", lambda *args: Slow())
    payload = dict(recipient="friend@example.org", request_id="a"*32, subject="t", body="v")
    from tests.support.mail import wait_sent
    try:
        box.send(payload)
        assert started.wait(2)
        with pytest.raises(ValueError, match="发信"):
            second.disconnect()
        with pytest.raises(ValueError, match="发信"):
            second.send({**payload, "request_id": "b"*32})
        second.start()
        assert second.sent(payload["request_id"])["state"] == "sending"
    finally:
        second.stop()
        release.set()
    assert wait_sent(box, payload["request_id"])["state"] == "sent"
    second.disconnect()


@pytest.mark.parametrize("state", ["sending", "unknown", "failed"])
def test_queued_mail_never_reports_success(chat, monkeypatch, state):
    call, _, _, _, _ = chat
    found = call("lookup_email", {"contact": "小明"}, "lookup")
    draft = {**json.loads(found["content"]), "subject": "主题", "body": "正文"}
    monkeypatch.setattr(MailService, "send", lambda *a, **kw: {"state": state})
    monkeypatch.setattr("app.agents.tools._mail._TIMEOUT", 0)
    reply = call("send_email", draft, "send")
    assert reply["status"] != "ok" and "已发送" not in reply["content"]


class Device:
    elapsed = 0
    def __init__(self, stop):
        self.stop = stop
        self.times = []

    def command(self):
        if self.stop == "timeout":
            return ""
        if self.times and self.stop == "esc":
            return "stop"
        return "start"

    def target(self):
        if self.stop == "invalid":
            return None
        return "changed" if self.times and self.stop == "move" else "allowed"

    def click(self, target):
        assert target == "allowed"
        if self.stop == "unresponsive":
            return False
        self.times.append(self.elapsed)
        return True

    def sleep(self, elapsed):
        self.elapsed += elapsed


@pytest.mark.parametrize("reason,n", [("esc", 1), ("move", 1), ("cancel", 1), ("invalid", 0),
                                      ("timeout", 0), ("unresponsive", 0), ("ok", 3)])
def test_click_stop_and_counts(reason, n):
    device = Device(reason)
    result = click_loop(device, 3, 500, lambda: reason == "cancel" and bool(device.times),
                        sleep=device.sleep, clock=lambda: device.elapsed)
    assert device.times == [0, .5, 1][:n]
    assert (result.status == "ok") == (reason == "ok")
    assert str(n) in result.data


def test_click_requires_confirmation_and_respects_limits(chat, monkeypatch):
    import app.infra.windows_click as win
    call, _, _, reg, _ = chat
    monkeypatch.setattr(win, "WindowsClick", lambda: pytest.fail("未经确认或超限时不得接触桌面"))
    assert reg.execute("click_mouse", {"count": 1}).status == "denied"
    assert call("click_mouse", {"count": 1, "__confirmed": True}, "reject")["status"] == "rejected"
    assert call("click_mouse", {"count": 100, "interval_ms": 1000}, "too_long")["status"] == "error"


def test_native_messages_only_reach_a_private_hidden_window(monkeypatch):
    import sys
    if sys.platform != "win32":
        pytest.skip("仅 Windows")
    import ctypes as ct
    from ctypes import wintypes as wt
    from app.infra.windows_click import WindowsClick, Target

    device = WindowsClick()
    ui = device.ui
    # 自建、隐藏、无焦点的测试控件，全程不读取或移动真实鼠标，也不注册系统热键。
    ui.CreateWindowExW.restype = wt.HWND
    hwnd = ui.CreateWindowExW(0, "STATIC", "pet-test", 0, 0, 0, 30, 30, None, None, None, None)
    assert hwnd
    ui.SetWindowLongPtrW.argtypes = [wt.HWND, ct.c_int, ct.c_void_p]
    ui.SetWindowLongPtrW.restype = ct.c_void_p
    ui.DestroyWindow.argtypes = [wt.HWND]
    messages = []

    @ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    def receive(window, message, wp, lp):
        if message in (0x201, 0x202):
            messages.append((window, message, wp, lp))
        return 0

    old = ui.SetWindowLongPtrW(hwnd, -4, receive)
    try:
        assert old
        target = Target(hwnd, hwnd, 0, (10, 15), (10, 15))
        monkeypatch.setattr(device, "target", lambda: target)
        monkeypatch.setattr(device, "command", lambda: "start")
        assert click_loop(device, 3, 100, lambda: False).status == "ok"
        assert messages == [(hwnd, msg, wp, 10 | (15 << 16)) for msg, wp in [(0x201, 1), (0x202, 0)] * 3]
    finally:
        if old:
            ui.SetWindowLongPtrW(hwnd, -4, old)
        ui.DestroyWindow(hwnd)


@pytest.mark.parametrize("action", ["send", "copy", "reject", "unknown", "generic"])
def test_chat_desktop_message_requires_single_use_choice(chat, monkeypatch, action):
    from app.infra import desktop_message as msg, windows_desktop
    from app.infra.desktop_plan import Window, current_plan
    from tests.tools.test_desktop_message import MockApp, DRAFT
    app = MockApp()
    if action == "unknown":
        app.submit = lambda w, s, body: app.writes.append(body)
    monkeypatch.setattr(msg, "adapter_for", lambda w: app)
    target = Window(1, 23, "练习", "test.exe", 1)
    monkeypatch.setattr(windows_desktop, "identity", lambda hwnd: target)
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: {"练习": target})
    monkeypatch.setattr(windows_desktop, "execute", lambda *_: pytest.fail("不得普通点击"))
    ctx = RunContext("message", "message", "test", RequestBudget())
    ctrl = RiskyToolConfirm()
    def choose(*_):
        assert current_plan.get().review.can_send
        if action == "generic":
            return True
        if action == "reject":
            return False
        return msg.MessageChoice("copy" if action == "copy" else "send", "编辑后的正文")
    ctrl.on_blocked(choose)
    gate = ctrl.as_middleware()
    reg = chat[3]
    async def invoke(cid):
        token = current_run_context.set(ctx)
        try:
            tool = _internal_tool_to_langchain(reg._tools["desktop_control"], reg)
            req = ToolCallRequest(tool=tool, tool_call={"type": "tool_call", "id": cid, "name": "desktop_control",
                                                       "args": {"steps": [DRAFT]}}, state={}, runtime=None)
            async def run(request):
                return await tool.ainvoke(request.tool_call)
            reply = await gate.awrap_tool_call(req, run)
            return reply.artifact or json.loads(reply.content)
        finally:
            current_run_context.reset(token)
    result = asyncio.run(invoke("one"))
    assert result["status"] == {"send": "ok", "copy": "ok", "reject": "rejected",
                                 "generic": "blocked", "unknown": "unknown"}[action]
    assert "编辑后的正文" not in str(result)
    if action in ("send", "unknown"):
        assert asyncio.run(invoke("one")) == result
        assert asyncio.run(invoke("two"))["status"] == "blocked"
        assert app.writes == ["编辑后的正文"]
    else:
        assert not app.writes


def test_desktop_task_scope_reuses_ordinary_same_window_actions(chat, monkeypatch):
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window, bind, Stop
    call, _, shown, *_ = chat
    a = Window(1, 11, "练习", "demo.exe", 1)
    b = Window(2, 22, "笔记", "notes.exe", 1)
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, [a, b], 1))
    monkeypatch.setattr(windows_desktop, "execute", lambda steps, scope, cancel: ["测试"] * len(steps))
    def invoke(cid, window="练习", **step):
        return call("desktop_control", {"steps": [dict(window=window, **(step or {"action": "observe"}))]}, cid)
    assert invoke("scope")["status"] == "ok"
    assert invoke("again", "当前窗口")["status"] == "ok"
    assert invoke("focus", action="focus")["status"] == "ok"
    assert len(shown) == 1
    assert invoke("ask", action="input", target="备注", text="文字")["status"] == "ok"
    assert invoke("other", "笔记")["status"] == "ok"
    assert invoke("first")["status"] == "ok"
    assert len(shown) == 3
    def stopped(*_):
        raise Stop("已取消")
    monkeypatch.setattr(windows_desktop, "execute", stopped)
    assert invoke("cancel")["status"] == "error"


def test_edge_submission_requires_one_confirmed_literal_request(chat, monkeypatch):
    from app.agents.prompting.intent import current_user_text
    from app.infra import windows_desktop
    from app.infra.desktop_plan import bind
    call, _, shown, _, _ = chat
    executions = []
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, [], 0))
    monkeypatch.setattr(windows_desktop, "execute",
                        lambda steps, scope, cancel: executions.append(steps) or ["已核对结果页地址"])
    def search(cid, query="什么是agent？"):
        return call("desktop_control", {"steps": [dict(action="search", window="Edge", text=query)]}, cid)["status"]
    token = current_user_text.set("用 Edge 只输入“什么是agent？”，不搜索")
    try:
        assert search("no") == "error"
        current_user_text.set("打开桌面的edge浏览器，在输入框输入“什么是agent？”进行搜索")
        assert search("partial", "agent") == "error"
        assert search("rewrite", "什么是agent?") == "error"
        assert not shown
        assert search("reject") == "rejected"
        assert search("scope") == "rejected"
        assert not executions
        assert search("once") == "ok"
        assert search("again") == "blocked"
        assert len(executions) == 1 and len(shown) == 3
    finally:
        current_user_text.reset(token)


def test_music_search_launch_and_play_are_bound_to_one_confirmation(chat, monkeypatch):
    from app.agents.prompting.intent import current_user_text
    from app.infra import windows_desktop
    from app.infra.desktop_plan import MusicOptions, bind, current_plan
    call, _, shown, _, _ = chat
    executions = []
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, [], 0))

    def execute(steps, scope, cancel, *, music):
        assert not scope and current_plan.get().music == music and not cancel()
        executions.append(music)
        return ["已核对播放栏。"]

    monkeypatch.setattr(windows_desktop, "execute", execute)
    step = dict(window="网易云音乐", action="search", text="人间白首")
    def invoke(cid, target=step):
        return call("desktop_control", {"steps": [target]}, cid)
    token = current_user_text.set("在网易云搜索“人间白首”")
    try:
        assert invoke("absent")["status"] == "error"
        current_user_text.set("打开网易云音乐搜索“人间白首”并播放")
        assert invoke("wrong", dict(step, text="另一首"))["status"] == "error"
        assert invoke("flag", dict(step, play=True))["status"] == "error"
        assert invoke("click", dict(window="网易云", action="click", target="play 播放"))["status"] == "error"
        assert not shown
        assert invoke("reject")["status"] == "rejected"
        assert not executions
        assert invoke("approved")["status"] == "ok"
        assert invoke("repeat")["status"] == "blocked"
        assert len(shown) == 2 and executions == [MusicOptions(launch=True, play=True)]
    finally:
        current_user_text.reset(token)


@pytest.mark.parametrize("outcome", ["success", "partial", "unknown"])
def test_music_chat_shows_the_verified_receipt_once(chat, monkeypatch, outcome):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import LLMConfig
    from app.infra import windows_desktop
    from app.infra.desktop_plan import UnverifiedAction, bind
    from app.ui.chat_window.confirm_dialog import confirmation_text

    shown, events = [], []
    receipt = "已核对搜索结果。" + {"success": "正在播放。", "partial": "未点击播放。",
                              "unknown": "无法确认播放状态。"}[outcome]

    class Planner(BaseChatModel):
        @property
        def _llm_type(self):
            return "music-fixture"

        def bind_tools(self, tools, **kwargs):
            names = {tool.name for tool in tools}
            assert "desktop_control" in names and "open_app" not in names
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if any(isinstance(m, ToolMessage) for m in messages):
                pytest.fail("本地核实结果不应再交给模型改写或重新规划")
            step = dict(window="网易云音乐", action="search", text="人间白首")
            call = dict(id="music", name="desktop_control", args={"steps": [step]})
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])

    def execute(steps, scope, cancel, *, music):
        assert not scope and music.launch and music.play
        if outcome == "unknown":
            raise UnverifiedAction(receipt)
        return [{"not_played": receipt} if outcome == "partial" else receipt]

    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, [], 0))
    monkeypatch.setattr(windows_desktop, "execute", execute)
    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Planner())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), chat[3], "测试", thread_id="music",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    agent.on_confirm_needed(lambda cid, name, args: shown.append(confirmation_text(name, args)) or True)
    try:
        agent.run_sync_streaming([{"role": "user", "content": "打开网易云音乐搜索“人间白首”并播放"}],
                                 on_event=events.append)
        assert len(shown) == 1 and all(word in shown[0] for word in ("人间白首", "启动", "播放记录"))
        assert events[-1].payload["status"] == outcome
        assert events[-1].payload["text"] == receipt
        assert len([e for e in events if e.kind == "tool"]) == 1
    finally:
        agent.close()


def test_calculator_launch_reuses_existing_window_only_for_calculation(chat, monkeypatch):
    from app.agents.prompting.intent import current_action_intent, current_user_text
    from app.infra import windows_desktop
    _, _, _, reg, _ = chat
    names = []
    monkeypatch.setattr(windows_desktop, "calculator_is_open", lambda: True)
    registry = SimpleNamespace(resolve=lambda name, **kwargs: names.append(name) or "calc.exe")
    monkeypatch.setattr("app.core.platform.app_registry.get_registry", lambda: registry)
    monkeypatch.setattr("os.startfile", lambda _: None, raising=False)
    intent = current_action_intent.set("desktop")
    text = current_user_text.set("帮我打开计数器，并且计算1300加14等于多少")
    try:
        start = reg.get("open_app").fn
        assert "无需再次启动" in start("计数器") and "无需再次启动" in start("计算器")
        assert not names
        monkeypatch.setattr(windows_desktop, "calculator_is_open", lambda: False)
        assert "已启动" in start("计数器")
        assert names == ["计算器"]
        current_user_text.set("打开计数器")
        start("计数器")
        assert names[-1] == "计数器"
    finally:
        current_user_text.reset(text)
        current_action_intent.reset(intent)


def test_desktop_vision_ordinary_yes_cannot_upload(chat, monkeypatch):
    from app.agents.tools import _desktop_vision as vision
    from app.infra import windows_desktop
    from app.infra.desktop_plan import Window
    call, *_ = chat
    monkeypatch.setattr(windows_desktop, "prepare", lambda _: {"练习": Window(1, 11, "练习", "demo.exe", 1)})
    monkeypatch.setattr(vision, "configured_vision", lambda: vision.VisionEndpoint("https://example.org", "test", False, ""))
    monkeypatch.setattr(windows_desktop, "execute", lambda *_: pytest.fail("普通允许不应截图"))
    result = call("desktop_control", {"steps": [{"window": "练习", "action": "vision", "target": "图标"}]}, "test")
    assert result["status"] == "rejected"


def test_site_search_launch_only_is_partial_and_cannot_claim_results(chat, monkeypatch):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.agents.tools import _system
    from app.core.configuration.config import LLMConfig
    _, _, _, reg, _ = chat
    events, opened = [], []
    url = "https://example.org/search?q=test"

    class Model(BaseChatModel):
        @property
        def _llm_type(self):
            return "site-fixture"

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if any(isinstance(m, ToolMessage) for m in messages):
                answer = AIMessage(content="搜索结果已经加载，找到了四条视频。")
            else:
                answer = AIMessage(content="", tool_calls=[dict(id="site", name="open_website", args={"url": url})])
            return ChatResult(generations=[ChatGeneration(message=answer)])

    monkeypatch.setattr(_system, "_probe_reachable", lambda _: True)
    monkeypatch.setattr(_system.webbrowser, "open", lambda link: opened.append(link) or True)
    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Model())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), reg, "测试", thread_id="test-site",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    try:
        agent.run_sync_streaming([{"role": "user", "content": "浏览器点开抖音搜索test"}], on_event=events.append)
        assert opened == [url]
        assert events[-1].payload["status"] == "partial"
        assert "还没核实" in events[-1].payload["text"]
        assert all("已经加载" not in e.payload.get("text", "") for e in events)
    finally:
        agent.close()


@pytest.mark.parametrize("goal", ["给微信文件传输助手发送一段自我介绍", "通过微信给小明发条消息",
                                 "给文件传输助手发一段自我介绍", "帮我打开微信文件传输助手",
                                 "给小明发微信说晚上好", "替我回复小明的微信，十分钟后到",
                                 "给文件传输助手打个招呼", "用微信给小明发：明天见",
                                 "给小明发一条微信，告诉他我到了", "在微信给小明发文字说我到了"])
def test_wechat_goals_use_desktop_tools(goal):
    assert detect_action_intent(goal) == "desktop"


def test_file_helper_draft_end_to_end_without_screen_or_send(chat, monkeypatch):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from app.agents.llm import provider
    from app.agents.runtime.langchain_agent import LangChainAgent, LangChainAgentConfig
    from app.core.configuration.config import LLMConfig
    from app.infra import windows_desktop
    from app.infra.desktop_message import MessageChoice
    from app.infra.desktop_plan import Window, bind
    from app.ui.chat_window.confirm_dialog import confirmation_text

    events, shown = [], []
    window = Window(1, 11, "微信", "Weixin.exe", 1)
    monkeypatch.setattr(windows_desktop, "prepare", lambda steps: bind(steps, [window], 1))
    monkeypatch.setattr(windows_desktop, "execute", lambda *_: pytest.fail("草稿无需读屏"))
    class Planner(BaseChatModel):
        @property
        def _llm_type(self):
            return "draft-fixture"

        def bind_tools(self, tools, **kwargs):
            assert "desktop_control" in {tool.name for tool in tools}
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            step = dict(window="微信", action="draft", target="文件传输助手", text="你好，我是桌宠。", send=True)
            calls = [] if any(isinstance(m, ToolMessage) for m in messages) else [
                dict(id="draft1", name="desktop_control", args={"steps": [step]})]
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content="" if calls else "已经成功发送", tool_calls=calls))])

    def approve(cid, name, args):
        review = confirmation_text(name, args)
        shown.append(review)
        assert not review.can_send
        return MessageChoice("copy", "仅留本机的修改")

    monkeypatch.setattr(provider, "create_model", lambda *a, **kw: Planner())
    agent = LangChainAgent(LLMConfig(api_key="test", model="fixture"), chat[3], "测试", thread_id="test-draft",
                           cfg=LangChainAgentConfig(enable_checkpointer=False))
    agent.on_confirm_needed(approve)
    try:
        agent.run_sync_streaming([{"role": "user", "content": "给微信文件传输助手发一段自我介绍"}], on_event=events.append)
        end = events[-1].payload
        assert len(shown) == 1 and "文件传输助手" in shown[0].details()
        assert end["status"] == "partial" and "已复制" in end["text"] and "未填写或发送" in end["text"], end
        assert "成功发送" not in str(events) and "仅留本机的修改" not in str(events)
    finally:
        agent.close()
