"""用户动作意图识别；模型请求行为由 LangChain 适配器测试覆盖。"""
from app.agents.prompting.intent import detect_action_intent

class TestDetectActionIntent:
    """LLMClient 暴露的意图识别接口。"""

    def test_open_app_intent(self):
        from app.agents.prompting.intent import (detect_action_intent)
        assert detect_action_intent("帮我打开 QQ") == "open_app"
        assert detect_action_intent("打开 Chrome") == "open_app"
        assert detect_action_intent("启动 VS Code") == "open_app"
        assert detect_action_intent("拉起 微信") == "open_app"
        assert detect_action_intent("开 记事本") == "open_app"

    def test_add_reminder_intent(self):
        from app.agents.prompting.intent import (detect_action_intent)
        assert detect_action_intent("30 分钟后提醒我喝水") == "add_reminder"
        assert detect_action_intent("设个提醒：明天 9 点开会") == "add_reminder"
        assert detect_action_intent("5 秒后提醒我看手机") == "add_reminder"

    def test_remember_fact_intent(self):
        from app.agents.prompting.intent import (detect_action_intent)
        assert detect_action_intent("记住：我喜欢冰美式") == "remember_fact"
        assert detect_action_intent("记住主人不吃香菜") == "remember_fact"

    def test_query_intent(self):
        from app.agents.prompting.intent import (detect_action_intent)
        assert detect_action_intent("现在几点了") == "query"
        assert detect_action_intent("今天周几") == "query"
        assert detect_action_intent("今天几号") == "query"

    def test_no_intent_for_chitchat(self):
        """闲聊类消息不应识别为工具动作。"""
        from app.agents.prompting.intent import (detect_action_intent)
        assert detect_action_intent("你好呀") is None
        assert detect_action_intent("陪我聊聊天") is None
        assert detect_action_intent("今天心情不错") is None
        assert detect_action_intent("") is None
        assert detect_action_intent(None) is None

    def test_url_not_open_app(self):
        """URL 类应走 open_website，不是 open_app。"""
        from app.agents.prompting.intent import (detect_action_intent)
