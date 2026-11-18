"""Agent 运行参数的轻量入口，统一使用配置加载层定义的默认值。"""
from app.core.configuration.config import LangChainConfig as LangChainAgentConfig

__all__ = ["LangChainAgentConfig"]
