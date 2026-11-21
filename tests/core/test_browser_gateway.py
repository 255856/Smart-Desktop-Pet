# -*- coding: utf-8 -*-
"""browser 网关：playwright 的工具不原生下发，只经网关按需调用。"""
import os
import sys
import asyncio
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from app.core.qt.qt_compat import QApplication  # noqa: E402


def _reg_with_fake_browser():
    """造一个注册表：里面塞两个假的 playwright 工具。"""
    from app.agents.tools import Tool
    from app.agents.tools._browser_gateway import register
    from app.agents.tools._core import ToolRegistry

    reg = ToolRegistry()
    reg.register(Tool(
        name='mcp_playwright_browser_navigate',
        description='open a url',
        parameters={'type': 'object', 'properties': {'url': {'type': 'string'}}},
        fn=lambda **kw: 'navigated:' + str(kw.get('url')),
        gateway_only=True,
    ))
    reg.register(Tool(
        name='mcp_playwright_browser_run_code_unsafe',
        description='run js',
        parameters={'type': 'object', 'properties': {}},
        fn=lambda **kw: 'should never run',
        gateway_only=True,
    ))
    register(reg)
    return reg


def test_gateway_only_tools_are_not_exposed_to_the_model(qapp):
    """原生工具表里**不能**有 playwright 的工具（省 9.5k token）。"""
    reg = _reg_with_fake_browser()
    names = reg.names(10)
    assert 'mcp_playwright_browser_navigate' not in names, names
    # 但它仍然在注册表里（网关要能分发到）
    assert 'mcp_playwright_browser_navigate' in reg._tools


def test_gateway_dispatches_by_action(qapp):
    """browser(action=...) → 真的调到那个工具。"""
    reg = _reg_with_fake_browser()
    gw = reg._tools['browser']
    out = gw.fn(action='browser_navigate', args={'url': 'https://example.com'})
    assert 'navigated:https://example.com' in str(out), out


def test_gateway_schema_accepts_object_in_standard_backend():
    from app.agents.runtime.langchain_agent import _internal_tool_to_langchain

    reg = _reg_with_fake_browser()
    gw = reg._tools['browser']
    assert gw.parameters['properties']['args']['type'] == 'object'
    assert gw.parameters['required'] == ['action']
    converted = _internal_tool_to_langchain(gw)
    payload = {'action': 'browser_navigate', 'args': {'url': 'https://example.com'}}
    validated = converted.args_schema.model_validate(payload)
    assert validated.model_dump(exclude_unset=True) == payload
    assert 'navigated:https://example.com' in converted.invoke(payload)


def test_gateway_rejects_string_args():
    reg = _reg_with_fake_browser()
    out = reg._tools['browser'].fn(action='browser_navigate', args='{"url":"https://example.com"}')
    assert 'args 必须是 JSON 对象' in str(out)
    assert 'navigated:' not in str(out)


def test_gateway_rejects_unknown_action(qapp):
    reg = _reg_with_fake_browser()
    gw = reg._tools['browser']
    out = str(gw.fn(action='nope', args={}))
    assert '没有 nope 这个动作' in out, out
    assert 'browser_navigate' in out, out   # 告诉模型能用哪些


def test_gateway_denies_unsafe_action(qapp):
    """页面里跑任意 JS 的那个动作**直接拒绝**（不给用）。"""
    reg = _reg_with_fake_browser()
    gw = reg._tools['browser']
    out = str(gw.fn(action='browser_run_code_unsafe', args={}))
    assert '不给用' in out, out
    assert 'should never run' not in out


def test_gateway_accepts_prefixed_action(qapp):
    """action 写成 mcp_playwright_browser_navigate 也认。"""
    reg = _reg_with_fake_browser()
    gw = reg._tools['browser']
    out = gw.fn(action='mcp_playwright_browser_navigate',
                args={'url': 'https://x.test'})
    assert 'navigated:https://x.test' in str(out), out


def test_gateway_enforces_underlying_allowlist(monkeypatch):
    from app.agents.tools import _core, _unlock

    reg = _reg_with_fake_browser()
    reg.seal_baseline()
    policy = _core.AllowlistPolicy(frozenset({'browser'}), (), True)
    monkeypatch.setattr(_core, 'load_tool_allowlist', lambda: policy)
    monkeypatch.setattr(_unlock, 'is_loaded', lambda: False)

    result = reg.execute('browser', {'action': 'browser_navigate'})

    assert result.status == 'denied'
    assert result.error_code == 'not_allowed'
    assert 'navigated:' not in result.data


def test_gateway_enforces_underlying_unlock_level(monkeypatch):
    from app.agents.tools import _unlock

    reg = _reg_with_fake_browser()
    monkeypatch.setattr(_unlock, 'is_loaded', lambda: True)
    monkeypatch.setattr(_unlock, 'is_unlocked',
                        lambda name, level: name == 'browser')

    result = reg.execute('browser', {'action': 'browser_navigate'})

    assert result.status == 'denied'
    assert result.error_code == 'level_locked'
    assert 'navigated:' not in result.data


@pytest.mark.parametrize("approval,expected", [(True, "ok"), (False, "rejected")])
def test_gateway_uses_bound_child_authorization_and_budget(monkeypatch, approval, expected):
    from langchain.agents.middleware.types import ToolCallRequest
    from app.agents.prompting.hallucination_guard import RiskyToolConfirm
    from app.agents.runtime.events import RunContext, current_run_context
    from app.agents.runtime.request_budget import RequestBudget, current_request_budget
    from app.agents.runtime.langchain_agent import _internal_tool_to_langchain
    from app.agents.tools import _risk

    reg = _reg_with_fake_browser()
    # 外层网关可用也不能跳过具体动作自己的高风险确认。
    monkeypatch.setitem(_risk.TOOL_RISK_LEVEL, 'mcp_playwright_browser_navigate', _risk.HIGH)
    gate = RiskyToolConfirm()
    confirmations = []
    gate.on_blocked(lambda cid, name, args: confirmations.append((name, args)) or approval)
    budget = RequestBudget()
    ctx = RunContext('browser-root', 'browser-root', 'browser-test', budget)
    async def run():
        a, b = current_run_context.set(ctx), current_request_budget.set(budget)
        try:
            tool = _internal_tool_to_langchain(reg._tools['browser'], reg)
            req = ToolCallRequest(tool=tool, tool_call={'type':'tool_call', 'id':'gw',
                'name':'browser', 'args':{'action':'browser_navigate','args':{'url':'https://example.com'}}},
                state={}, runtime=None)
            async def invoke(request):
                return await tool.ainvoke(request.tool_call)
            reply = await gate.as_middleware().awrap_tool_call(req, invoke)
            assert reply.artifact['status'] == expected, reply.content
            assert ('navigated:' in reply.content) is approval
        finally:
            current_request_budget.reset(b)
            current_run_context.reset(a)
    asyncio.run(run())
    assert confirmations == [('mcp_playwright_browser_navigate', {'url':'https://example.com'})]
    assert budget.tool_calls == int(approval)
