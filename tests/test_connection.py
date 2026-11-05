"""连接面板里能单测的逻辑：本机地址判定、会话级检索密钥注入。

不跑 Streamlit 脚本（那是 tests/test_connection_panel.py 的 AppTest），
这里只验证「检索密钥永不复用对话密钥」和「_is_local_url 精确匹配 host」。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
import streamlit as st

from config.settings import load_settings
from ui.connection import (
    SESSION_KEY,
    SESSION_SEARCH_KEY,
    _WIDGET_KEY,
    _WIDGET_SEARCH_KEY,
    _candidate_settings,
    _is_local_url,
    clear_session,
    effective_settings,
)

CONVERSATION_KEY = "sk-conversation-1234567890"


@pytest.fixture(autouse=True)
def _clean_session_state():
    """每个用例前后都清空会话：bare 模式下 st.session_state 是进程级共享的。"""
    clear_session()
    yield
    clear_session()


def _base(**over):
    base = replace(
        load_settings(dotenv=""),
        api_key=CONVERSATION_KEY,
        search_provider="deepseek",
        search_endpoint="https://api.example.com/v1/tools/search",
        search_api_key="",
    )
    return replace(base, **over) if over else base


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434/v1",
        "http://localhost:8000/v1",
        "http://[::1]:8080/v1",
        "http://0.0.0.0:9090",
        "127.0.0.1:11434",
        "localhost:11434/v1",
        "  http://LOCALHOST:11434  ",
    ],
)
def test_本机地址判为真(url):
    assert _is_local_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        # 以前用子串匹配，这一条会被误判成本机
        "https://evil.com/localhost",
        "https://evil.com/?next=http://127.0.0.1",
        "https://evil.com/#localhost",
        "https://localhost.evil.com",
        "https://127.0.0.1.evil.com",
        "https://api.deepseek.com/localhost",
        "https://[::1].evil.com",
        "",
        "   ",
    ],
)
def test_本机地址反例判为假(url):
    assert _is_local_url(url) is False


def test_会话检索密钥会注入到_effective_settings():
    base = _base()
    st.session_state[SESSION_KEY] = "sk-session-conversation-1"
    st.session_state[SESSION_SEARCH_KEY] = "sk-search-session-9999"

    eff = effective_settings(base)

    assert eff.api_key == "sk-session-conversation-1"
    assert eff.search_api_key == "sk-search-session-9999"
    assert eff.search_api_key != eff.api_key
    # 原 Settings 对象不被就地修改
    assert base.search_api_key == ""


def test_只填对话密钥时检索密钥仍为空():
    """S-03 的核心：填了对话密钥不等于配了检索密钥。"""
    base = _base()
    st.session_state[SESSION_KEY] = "sk-session-conversation-1"

    eff = effective_settings(base)

    assert eff.api_key == "sk-session-conversation-1"
    assert eff.search_api_key == ""


def test_没有会话检索密钥时回落的是_env_搜索密钥():
    base = _base(search_api_key="sk-search-env-7777")

    eff = effective_settings(base)

    assert eff.search_api_key == "sk-search-env-7777"
    assert eff.search_api_key != eff.api_key


def test_测试连接也会带上面板里的检索密钥():
    st.session_state[_WIDGET_KEY] = "sk-session-conversation-1"
    st.session_state[_WIDGET_SEARCH_KEY] = "sk-search-widget-5555"

    cand = _candidate_settings(_base())

    assert cand.search_api_key == "sk-search-widget-5555"
    assert cand.api_key == "sk-session-conversation-1"


def test_清除会话会同时清掉检索密钥():
    st.session_state[SESSION_SEARCH_KEY] = "sk-search-session"

    clear_session()

    assert SESSION_SEARCH_KEY not in st.session_state
