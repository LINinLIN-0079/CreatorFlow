"""重试与修复策略的验收用例（对应"失败分类处置"的七种情形）。

设计约束（来自需求）：
1. 首次失败要把**可操作的原因**回喂给模型，而不是只把英文校验错误塞回去；
2. 按失败类型分别处置：格式/字段 → 模型修；截断 → 放宽 token 上限；超时/限流 → 有限重试 + 退避；
   配置错误（密钥/权限）→ 直接报，不做无意义重生成；
3. 每次重新生成后必须重新跑原有校验，不认"模型说自己改好了"；
4. 自动重试最多 2 次，到上限要如实报错，不能把失败伪装成成功；
5. 不得为了成功率放宽字段/来源校验——无效来源只能进待核实，不能自动换成别的来源。
"""

from __future__ import annotations

import dataclasses
import json
import random
from pathlib import Path

import httpx
import pytest

from core.enums import ContentType, LlmErrorClass, ProjectType, ReviewStatus
from core.llm_io import ClaimOut, StrategyOut
from core.validation import run_validation
from services import mock_llm
from services.llm_client import (
    CONFIG_ERRORS,
    FORMAT_ERRORS,
    MAX_REPAIR_ATTEMPTS,
    TRANSIENT_ERRORS,
    LLMClient,
    LlmError,
)
from tests.factories import make_project, make_source

PROJECT = make_project(project_type=ProjectType.intangible_heritage)
SOURCES = [make_source(PROJECT.id, source_id=f"S{n}") for n in (1, 2, 3)]
SECRET = "sk-test-abcdef123456"


def _chat(content: str, *, status: int = 200, finish: str | None = "stop") -> httpx.Response:
    choice: dict[str, object] = {"message": {"content": content}}
    if finish is not None:
        choice["finish_reason"] = finish
    return httpx.Response(
        status,
        json={"choices": [choice], "usage": {"prompt_tokens": 10, "completion_tokens": 20}},
    )


def _live(settings, **overrides):
    base = dataclasses.replace(settings, llm_mode="live", api_key=SECRET, max_tokens=4000)
    return dataclasses.replace(base, **overrides)


def _client(settings, handler, *, calls: list[httpx.Request] | None = None) -> LLMClient:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return handler(request)

    return LLMClient(
        settings,
        transport=httpx.MockTransport(wrapped),
        sleep=lambda _s: None,
        rng=random.Random(7),
    )


def _valid() -> str:
    return mock_llm.strategy_out(PROJECT, SOURCES).model_dump_json()


def _ask(client: LLMClient):
    return client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )


# ── 分类常量本身也要能被审计 ────────────────────────────────────────────
def test_失败分类覆盖了全部错误码且互不重叠() -> None:
    assert not (FORMAT_ERRORS & TRANSIENT_ERRORS)
    assert not (FORMAT_ERRORS & CONFIG_ERRORS)
    assert not (TRANSIENT_ERRORS & CONFIG_ERRORS)
    covered = FORMAT_ERRORS | TRANSIENT_ERRORS | CONFIG_ERRORS
    rest = set(LlmErrorClass) - covered
    # 剩下的只能是不该自动重试的（UNKNOWN 等），不允许漏掉任何"该重试"的
    assert rest == {LlmErrorClass.UNKNOWN}


def test_自动重试上限是两次() -> None:
    assert MAX_REPAIR_ATTEMPTS == 2


# ── 1. 首次成功 ─────────────────────────────────────────────────────────
def test_首次就成功不做任何重试(settings, tmp_path) -> None:
    client = _client(_live(settings, log_dir=tmp_path), lambda request: _chat(_valid()))

    result = _ask(client)

    assert result.retry_count == 0
    assert result.first_error_class is None
    assert [a.status for a in result.attempts] == ["ok"]


# ── 2. 首次失败、二次成功（且原因被回喂）───────────────────────────────
def test_首次失败但二次成功且原因回喂模型(settings, tmp_path) -> None:
    calls: list[httpx.Request] = []
    replies = iter([_chat('{"objective": ""}'), _chat(_valid())])
    client = _client(_live(settings, log_dir=tmp_path), lambda request: next(replies), calls=calls)

    result = _ask(client)

    assert [a.status for a in result.attempts] == ["failed", "ok"]
    assert result.first_error_class is LlmErrorClass.SCHEMA_MISMATCH
    assert result.retry_count == 1
    # 第二次请求体里必须带着可操作的修复摘要与"不许改业务"的约束
    repair_body = calls[1].content.decode("utf-8")
    assert "未通过校验" in repair_body
    assert "SCHEMA_MISMATCH" in repair_body
    assert "必须保持" in repair_body
    # 重新生成后仍然走的是同一套 pydantic 校验（拿到的是校验后的模型，而不是原始文本）
    assert isinstance(result.data, StrategyOut)


# ── 3. 多次失败到底、如实报错 ───────────────────────────────────────────
def test_连续失败到上限就停手并如实报错(settings, tmp_path) -> None:
    calls: list[httpx.Request] = []
    client = _client(
        _live(settings, log_dir=tmp_path),
        lambda request: _chat('{"objective": ""}'),
        calls=calls,
    )

    with pytest.raises(LlmError) as caught:
        _ask(client)

    error = caught.value
    assert error.error_class is LlmErrorClass.SCHEMA_MISMATCH
    assert len(error.attempts) == 1 + MAX_REPAIR_ATTEMPTS
    assert len(calls) == 1 + MAX_REPAIR_ATTEMPTS
    assert error.retryable is False
    assert "仍失败" in error.message_zh
    # S-08：默认不落原文；复盘要靠 attempts 里的 response_text / 复现带子
    assert not list((tmp_path / "debug").glob("*"))


# ── 4. 配置错误：不重试、不修复 ─────────────────────────────────────────
def test_密钥错误直接报配置问题不做无意义重生成(settings, tmp_path) -> None:
    calls: list[httpx.Request] = []
    client = _client(
        _live(settings, log_dir=tmp_path),
        lambda request: _chat("", status=401),
        calls=calls,
    )

    with pytest.raises(LlmError) as caught:
        _ask(client)

    error = caught.value
    assert error.error_class is LlmErrorClass.AUTH
    assert len(calls) == 1, "配置错误不重试"
    assert len(error.attempts) == 1
    assert "配置问题" in error.message_zh
    assert "重新生成没有意义" in error.message_zh


# ── 5. 无效来源 ID：只进待核实，绝不自动替换 ────────────────────────────
def test_无效来源ID不会被自动替换成别的来源() -> None:
    outs = [
        ClaimOut(text="体验课需要提前预约。", candidate_source_ids=["S9"], claim_kind="factual"),
        ClaimOut(text="包体尺寸为 38x34x10cm。", candidate_source_ids=["S1"], claim_kind="factual"),
    ]

    result = run_validation(
        PROJECT.id,
        "cnt_0000000000000001",
        outs,
        known_source_ids={s.source_id for s in SOURCES},
    )

    bad = [c for c in result.claims if "预约" in c.text][0]
    assert bad.review_status is ReviewStatus.needs_review, "无效来源不能让它变成已确认"
    assert bad.candidate_source_ids == ["S9"], "原始来源必须保留，不能被悄悄换掉"
    assert bad.validated_source_ids == [], "不存在的来源不能被当成已验证"
    codes = {issue.code.value for issue in result.issues}
    assert "source_id_not_found" in codes

    good = [c for c in result.claims if "38x34" in c.text][0]
    assert good.validated_source_ids == ["S1"]
    assert good.review_status is ReviewStatus.needs_review, "结构校验通过 ≠ 事实已核实"


# ── 6. 截断：先放宽 token 上限，而不是把残句当修复喂回去 ────────────────
def test_截断输出会自动放宽上限后成功(settings, tmp_path) -> None:
    seen: list[int] = []
    half = _valid()[: max(20, len(_valid()) // 2)]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["max_tokens"])
        return _chat(half, finish="length") if len(seen) == 1 else _chat(_valid())

    client = _client(_live(settings, log_dir=tmp_path, max_tokens=2000), handler)

    result = _ask(client)

    assert seen == [2000, 4000]
    assert result.first_error_class is LlmErrorClass.INVALID_JSON
    assert result.retry_count == 1
    assert [a.status for a in result.attempts] == ["failed", "ok"]


# ── 7. 超时：有限重试 + 退避；用尽后如实报错 ────────────────────────────
def test_超时两次后第三次成功(settings, tmp_path) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if len(calls) < 3:
            raise httpx.ReadTimeout("timeout")
        return _chat(_valid())

    client = _client(_live(settings, log_dir=tmp_path, max_attempts=4), handler, calls=calls)

    result = _ask(client)

    assert [a.error_class for a in result.attempts] == [
        LlmErrorClass.TIMEOUT,
        LlmErrorClass.TIMEOUT,
        None,
    ]
    assert result.retry_count == 2


def test_超时用尽后报超时而不是格式错误(settings, tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    client = _client(_live(settings, log_dir=tmp_path, max_attempts=3), handler)

    with pytest.raises(LlmError) as caught:
        _ask(client)

    assert caught.value.error_class is LlmErrorClass.TIMEOUT
    assert len(caught.value.attempts) <= 1 + MAX_REPAIR_ATTEMPTS


# ── 6/8. 结果日志：首次失败类型、重试次数、耗时，且不含密钥 ──────────────
def test_结果日志含首次失败与重试次数且不含密钥(settings, tmp_path, caplog) -> None:
    replies = iter([_chat('{"objective": ""}'), _chat(_valid())])
    client = _client(_live(settings, log_dir=tmp_path / "logs"), lambda request: next(replies))

    with caplog.at_level("INFO", logger="services.llm_client"):
        _ask(client)

    text = caplog.text
    assert "llm outcome" in text
    assert "first_error=SCHEMA_MISMATCH" in text
    assert "retries=1" in text
    assert "elapsed_ms=" in text
    assert SECRET not in text, "日志里不能出现密钥"
