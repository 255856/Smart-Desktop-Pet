"""推理与正文的纯文本提取契约；流式行为在 test_model_provider.py 验证。"""

def test_extract_text_chunk_only_returns_content():
        """_extract_text_chunk 工具函数只返回 content，不返回 reasoning。"""
        from app.agents.llm.response import (_extract_text_chunk, _extract_reasoning_chunk)
        # 只有 content
        assert _extract_text_chunk({"content": "hi"}) == "hi"
        # 只有 reasoning → 应返回空字符串（这是关键差异）
        assert _extract_text_chunk({"reasoning_content": "思考"}) == ""
        assert _extract_text_chunk({"reasoning": "思考"}) == ""
        # 两者都有 → 只返回 content
        assert _extract_text_chunk(
            {"content": "hi", "reasoning_content": "思考"}) == "hi"
        # 都没有 → 空
        assert _extract_text_chunk({}) == ""
        # reasoning 提取辅助函数
        assert _extract_reasoning_chunk({"reasoning_content": "r"}) == "r"
        assert _extract_reasoning_chunk({"content": "c"}) == ""
        assert _extract_reasoning_chunk({}) == ""

def test_answer_from_reasoning_prefers_last_paragraph():
        """思考痕迹里优先取最后一段（模型习惯把答案写在末尾）。"""
        from app.agents.llm.response import (_answer_from_reasoning)
        assert _answer_from_reasoning("前面在想\n\n最终答案") == "最终答案"
        assert _answer_from_reasoning("") == ""
        # 没有空行分隔时整段返回
        assert _answer_from_reasoning("只有一段") == "只有一段"
