"""构造 LLM 客户端的工厂。

单独一层是为了守住分层：`ui/` 只允许 import `services.*` 的编排函数，
不允许自己碰 `httpx`、不允许 import `services.llm_client`。
UI 想拿客户端，只能来这里要一个已经配好的实例。
"""

from __future__ import annotations

from config.settings import Settings
from services.llm_client import LLMClient
from core.prompts import DEFAULT_REGISTRY

__all__ = ["build_llm"]


def build_llm(settings: Settings) -> LLMClient:
    """按当前设置构造客户端；模式（live/mock/replay）由 settings 决定。"""
    return LLMClient(settings, registry=DEFAULT_REGISTRY)
