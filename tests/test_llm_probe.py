"""连接自检（`services/llm_probe.py`）的单元测试。

只为证明三件事：
1. 常见失败能被翻译成**人话**（不是说"HTTPError"）；
2. 失败文案里**绝不出现密钥**；
3. 没密钥时不去打网络。
"""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from config.settings import Settings
from services.llm_probe import mask_key, probe_connection

API_KEY = "sk-test-0123456789abcdef"


@pytest.fixture
def live(settings: Settings) -> Settings:
    """一个有密钥的 live 设置（`settings` fixture 已把目录指到 tmp_path）。"""
    return replace(settings, api_key=API_KEY, llm_mode="live")


def _route(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_没有密钥时直接返回离线提示且不发请求(settings: Settings) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不该被调用
        calls.append(str(request.url))
        return httpx.Response(200, json={"choices": []})

    result = probe_connection(settings, transport=_route(handler))

    assert result.ok is False
    assert result.mode == "mock"
    assert "离线演示" in result.message_zh
    assert calls == []


def test_成功返回时给出耗时与模型名(live: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    result = probe_connection(live, transport=_route(handler))

    assert result.ok is True
    assert result.mode == "live"
    assert result.http_status == 200
    assert "连接成功" in result.message_zh
    assert live.model in result.message_zh
    assert result.latency_ms >= 0


def test_密钥无效时给出401人话且不泄漏密钥(live: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    result = probe_connection(live, transport=_route(handler))

    assert result.ok is False
    assert result.error_class == "AUTH"
    assert "401" in result.message_zh
    assert API_KEY not in result.message_zh
    assert "sk-test" not in result.message_zh


def test_限流归为rate_limit(live: Settings) -> None:
    result = probe_connection(
        live, transport=_route(lambda request: httpx.Response(429, json={}))
    )

    assert result.ok is False
    assert result.error_class == "RATE_LIMIT"
    assert "429" in result.message_zh


def test_地址或模型不存在时提示404细节(live: Settings) -> None:
    result = probe_connection(
        live, transport=_route(lambda request: httpx.Response(404, json={}))
    )

    assert result.ok is False
    assert result.error_class == "UNKNOWN"
    assert live.model in result.message_zh


def test_返回体不是json或为空时判empty_response(live: Settings) -> None:
    result = probe_connection(
        live, transport=_route(lambda request: httpx.Response(200, text="not json"))
    )

    assert result.ok is False
    assert result.error_class == "EMPTY_RESPONSE"


def test_超时归为timeout(live: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("boom", request=request)

    result = probe_connection(live, transport=_route(handler))

    assert result.ok is False
    assert result.error_class == "TIMEOUT"
    assert "超时" in result.message_zh


def test_连不上主机也归为timeout并给出地址(live: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    result = probe_connection(live, transport=_route(handler))

    assert result.ok is False
    assert result.error_class == "TIMEOUT"
    assert live.base_url in result.message_zh


def test_服务端5xx不冒充成功(live: Settings) -> None:
    result = probe_connection(
        live, transport=_route(lambda request: httpx.Response(503, json={}))
    )

    assert result.ok is False
    assert result.http_status == 503


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("", "（未配置）"),
        ("short", "…"),
        ("sk-abcdefghijklmnop", "sk-…mnop"),
        ("1234567890abcdef", "…cdef"),
    ],
)
def test_密钥遮码规则(key: str, expected: str) -> None:
    assert mask_key(key) == expected
