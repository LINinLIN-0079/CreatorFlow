"""模型清单解析：不同网关的 `/models` 形状。

真实案例：内网 vLLM/KServe 网关返回 `{"items":[{"id":9,"name":"Qwen3.6-35B-A3B-W8A8"}]}`，
`id` 是自增整数、真正的模型名在 `name` 里。旧实现只认 `data` + 字符串 id，
于是"刷新模型"永远显示清单为空——手填能用，但会让人以为服务商没给清单。
"""

from __future__ import annotations

import dataclasses
import json

import httpx
import pytest

from config.settings import load_settings
from services.llm_probe import list_models


@pytest.fixture()
def live_settings():
    base = load_settings(dotenv="")
    return dataclasses.replace(base, api_key="sk-test", base_url="http://127.0.0.1:9/v1")


def _client(payload: object) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


def test_openai_shape(live_settings):
    transport = _client({"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})
    ids, note = list_models(live_settings, transport=transport)
    assert ids == ["deepseek-chat", "deepseek-reasoner"]
    assert note == ""


def test_gateway_items_shape_with_integer_ids(live_settings):
    transport = _client(
        {"items": [{"id": 9, "name": "Qwen3.6-35B-A3B-W8A8"}, {"id": 8, "name": "other"}]}
    )
    ids, note = list_models(live_settings, transport=transport)
    assert ids == ["Qwen3.6-35B-A3B-W8A8", "other"]
    assert note == ""


def test_models_key_and_plain_array(live_settings):
    ids, _ = list_models(live_settings, transport=_client({"models": ["m1", "m2"]}))
    assert ids == ["m1", "m2"]
    ids, _ = list_models(live_settings, transport=_client(["m3"]))
    assert ids == ["m3"]


def test_empty_list_has_friendly_note(live_settings):
    ids, note = list_models(live_settings, transport=_client({"items": []}))
    assert ids == []
    assert "手填" in note


def test_bad_shape_has_friendly_note(live_settings):
    ids, note = list_models(live_settings, transport=_client({"unexpected": True}))
    assert ids == []
    assert "手填" in note


def test_duplicates_are_removed(live_settings):
    ids, _ = list_models(
        live_settings, transport=_client({"data": [{"id": "m"}, {"id": "m"}, {"id": "n"}]})
    )
    assert ids == ["m", "n"]


def test_http_error_is_not_fatal(live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    ids, note = list_models(live_settings, transport=httpx.MockTransport(handler))
    assert ids == []
    assert "手填" in note


def test_missing_key_returns_hint(live_settings):
    settings = dataclasses.replace(live_settings, api_key="")
    ids, note = list_models(settings, transport=_client({"data": []}))
    assert ids == []
    assert "密钥" in note
