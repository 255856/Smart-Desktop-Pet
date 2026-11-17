"""A completed tool call must let the next model call provide its final answer."""
import asyncio
from types import SimpleNamespace

from app.agents.runtime.agent import AgentLoop
from app.agents.tools import Tool, ToolRegistry


def test_force_tool_use_stops_after_tool_result():
    forced = []

    class Client:
        cfg = SimpleNamespace(max_tokens=1000)
        system_prompt = '测试'

        async def chat_stream_events(self, messages, tools=None, cancel_check=None,
                                     force_tool_use=False):
            forced.append(force_tool_use)
            if len(forced) == 1:
                yield 'finish', {'tool_calls': [{'id': 'clock', 'name': 'get_current_time',
                                                'arguments': '{}'}], 'content': ''}
            else:
                yield 'text', '现在是12:34。'
                yield 'finish', {'tool_calls': [], 'content': '现在是12:34。'}

    registry = ToolRegistry()
    registry.register(Tool(name='get_current_time', description='当前时间',
                           parameters={'type': 'object', 'properties': {}}, fn=lambda: '12:34'))
    agent = AgentLoop(Client(), registry)

    async def run():
        return [e async for e in agent.run([{'role': 'user', 'content': '现在几点了？'}])]

    events = asyncio.run(run())
    assert forced == [True, False]
    assert any(e[0] == 'tool' for e in events)
    assert ''.join(e[1] for e in events if e[0] == 'text') == '现在是12:34。'
