"""输出被 max_tokens 截断的处置。

用户真实反馈：连点 10 次全部失败，报「模型这次写得太单薄（Unterminated string starting at…）」。
两件事叠在一起——
1) 截断让 JSON 变成半句（finish_reason == "length"），重问同一句必然再截断；
2) JSONDecodeError 是 ValueError 的子类，被"太单薄"的分支吞掉，于是原因看起来像内容问题。
本文件把这两条都钉住。
"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from core.enums import LlmErrorClass, LlmMode
from core.llm_io import ContentOut
from services.llm_client import LLMClient
from tests.factories import make_project, make_source

PROJECT = make_project()
SOURCES = [make_source(PROJECT.id, "S1")]

# 一份"合规但被切断"的响应：字符串没闭合，与用户看到的报错一致
TRUNCATED = '{"title": "秋日琉璃", "body": "十月的博山，琉璃工坊里还在烧着炉子，这句被切断了'

VALID = json.dumps(
    {
        "title": "秋日琉璃体验课",
        "body": (
            "十月的博山，琉璃工坊里还在烧着炉子。先看几个数字：体验课一场九十分钟，"
            "含材料与烧制，成品七天可取。演示数据不是真实价格，只是用来说明流程能跑到哪一步。"
        ),
        "structured_sections": {"hashtags": ["#博山琉璃"]},
        "claims": [
            {
                "text": "体验课一场九十分钟",
                "evidence_text": "体验课一场九十分钟",
                "candidate_source_ids": ["S1"],
                "claim_kind": "factual",
            }
        ],
    },
    ensure_ascii=False,
)


def _resp(content: str, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        status_code=200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        },
    )


def _client(settings, handler) -> LLMClient:
    live = replace(settings, llm_mode=LlmMode.live, api_key="sk-test-1234567890abcdef")
    return LLMClient(live, transport=httpx.MockTransport(handler), sleep=lambda _s: None)


def _call(client: LLMClient):
    return client.generate_json(
        "social_post",
        out_model=ContentOut,
        project=PROJECT,
        sources=SOURCES,
        idempotency_key="test-key",
        content_type=None,
    )


def test_输出被截断时会自动放宽上限重试(settings) -> None:
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body["max_tokens"])
        if len(seen) == 1:
            return _resp(TRUNCATED, finish_reason="length")
        return _resp(VALID)

    result = _call(_client(settings, handler))

    assert [attempt.status for attempt in result.attempts] == ["failed", "ok"]
    assert result.data is not None
    # 第一次用配置值，第二次自动翻倍
    assert seen[0] == settings.max_tokens
    assert seen[1] == settings.max_tokens * 2


def test_始终截断时给的是上限提示而不是太单薄(settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _resp(TRUNCATED, finish_reason="length")

    with pytest.raises(Exception) as caught:
        _call(_client(settings, handler))

    # LLMClient 在服务层之外抛 LlmError；错误文案必须指向 max_tokens
    from services.llm_client import LlmError

    assert isinstance(caught.value, LlmError)
    assert caught.value.error_class is LlmErrorClass.INVALID_JSON
    assert "max_tokens" in caught.value.message_zh
    assert "太单薄" not in caught.value.message_zh


def test_普通JSON错误不会被说成写得太单薄(settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _resp('{"title": "半句就没了"', finish_reason="stop")

    from services.llm_client import LlmError

    with pytest.raises(LlmError) as caught:
        _call(_client(settings, handler))

    assert "太单薄" not in caught.value.message_zh
    assert "格式" in caught.value.message_zh
