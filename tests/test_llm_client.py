"""提示词与 LLM 客户端（02 的 SVC/PR 组）。

重点不是"能不能调通"，而是三条硬承诺：
1. 渲染出来的提示词里**不该出现**审核状态字段（模型连"能不能自己标已核实"的暗示都收不到）；
2. mock / replay / live 三模式共用同一套外层逻辑，无网络也能跑；
3. 失败要分类、要留痕、要能重试——不重试的错不该重试，该重试的错不能一次就放弃。
"""

from __future__ import annotations

import dataclasses
import json

import httpx
import pytest

from core.enums import ContentType, LlmErrorClass, LlmMode, ProjectType
from core.llm_io import ClaimOut, ContentOut, StrategyOut
from core.workflow import check_content_detail
from core.prompts import DEFAULT_REGISTRY, FORBIDDEN_TERMS
from services import mock_llm
from services.llm_client import LLMClient, LlmError, _CallResult
from tests.factories import make_project, make_source

PROJECT = make_project(project_type=ProjectType.intangible_heritage)
SOURCES = [make_source(PROJECT.id, source_id=f"S{n}") for n in (1, 2, 3)]


def _render(module: str, **kwargs) -> str:
    messages = DEFAULT_REGISTRY.render(module, project=PROJECT, sources=SOURCES, **kwargs)
    return "\n".join(m["content"] for m in messages)


# ── 提示词 ──────────────────────────────────────────────────────────────
def test_pr01_rendered_prompts_never_mention_review_fields() -> None:
    rendered = [
        _render("strategy"),
        _render("video_script", content_type=ContentType.short_video_script),
        _render("social_post", content_type=ContentType.social_post),
    ]
    for text in rendered:
        for term in FORBIDDEN_TERMS:
            assert term not in text, f"提示词里出现了 {term}，模型可能据此自行标注审核状态"


def test_pr02_prompt_carries_project_and_source_facts() -> None:
    text = _render("strategy")
    assert PROJECT.name in text
    for source in SOURCES:
        assert source.source_id in text


def test_pr03_video_prompt_asks_for_shots_and_social_for_hashtags() -> None:
    video = _render("video_script", content_type=ContentType.short_video_script)
    social = _render("social_post", content_type=ContentType.social_post)
    assert "分镜" in video
    assert "话题" in social or "标签" in social


def test_pr04_demo_sources_are_marked_in_prompt() -> None:
    demo = [make_source(PROJECT.id, source_id="S1", is_demo_data=True)]
    messages = DEFAULT_REGISTRY.render("strategy", project=PROJECT, sources=demo)
    assert "演示" in "\n".join(m["content"] for m in messages)


def test_pr05_versions_and_fingerprints_are_stable() -> None:
    assert DEFAULT_REGISTRY.version("strategy") == "strategy_v1"
    first = DEFAULT_REGISTRY.fingerprint("strategy")
    assert len(first) == 64 and first == DEFAULT_REGISTRY.fingerprint("strategy")


def test_pr06_repair_prompt_embeds_validation_error() -> None:
    messages = DEFAULT_REGISTRY.render_repair(errors="claims.0.text: String should have at least 1 character")
    assert "claims.0.text" in messages[-1]["content"]


def test_pr07_unknown_module_is_rejected() -> None:
    with pytest.raises((KeyError, ValueError)):
        DEFAULT_REGISTRY.render("no_such_module", project=PROJECT, sources=[])


def test_pr08_model_visible_schema_has_no_review_fields() -> None:
    for model in (StrategyOut, ContentOut, ClaimOut):
        names = set(model.model_fields)
        assert not names & {"review_status", "reviewer_note", "validated_source_ids"}
    payload = mock_llm.content_out(PROJECT, SOURCES, ContentType.social_post).model_dump()
    payload["review_status"] = "human_confirmed"
    with pytest.raises(Exception):
        ContentOut.model_validate(payload)


# ── 客户端 ──────────────────────────────────────────────────────────────
def _chat(content: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status,
        json={"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 10, "completion_tokens": 20}},
    )


def _client(settings, handler) -> LLMClient:
    return LLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
        rng=__import__("random").Random(7),
    )


def _live(settings, **overrides):
    return dataclasses.replace(settings, llm_mode=LlmMode.live, api_key="sk-test-12345678", **overrides)


def _valid_strategy_json() -> str:
    return mock_llm.strategy_out(PROJECT, SOURCES).model_dump_json()


def _video_copy_payload(shot_nos: list) -> dict:
    """4 段、每段台词 ≥20 字、正文 ≥200 字：只让 shot_no 成为唯一的差异点。"""
    segments = [
        {
            "no": index,
            "speech": f"第{index}段口播：这一段台词写得足够长，可以直接念出来给观众听。",
            "duration_s": 8,
            "shot_no": shot_no,
        }
        for index, shot_no in enumerate(shot_nos, start=1)
    ]
    return {
        "title": "测试口播文案",
        "body": "这是一段用于测试的口播文案正文。" * 20,
        "structured_sections": {"segments": segments},
        "claims": [],
    }


def test_lc01_mock_mode_needs_no_network(settings) -> None:
    client = _client(settings, handler=lambda request: _chat("unused"))
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert result.mode == "mock"
    assert isinstance(result.data, StrategyOut)
    assert [a.status for a in result.attempts] == ["ok"]
    assert result.meta.idempotency_key == "k1"


def test_lc02_mock_output_is_deterministic(settings) -> None:
    client = _client(settings, handler=lambda request: _chat("unused"))
    first = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    second = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert first.text == second.text
    assert first.request_hash == second.request_hash


def test_lc03_live_without_key_falls_back_to_mock(settings) -> None:
    client = _client(settings, handler=lambda request: _chat("boom"))
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert client.settings.effective_mode == "mock"
    assert result.mode == "mock"


def test_lc04_rate_limit_is_retried_then_succeeds(settings) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return _chat(_valid_strategy_json())

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert calls["n"] == 2
    assert result.attempts[0].error_class is LlmErrorClass.RATE_LIMIT
    assert result.attempts[-1].status == "ok"


def test_lc05_server_error_exhausts_attempts_and_is_retryable(settings) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    client = _client(_live(settings, max_attempts=3), handler)
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
        )
    assert excinfo.value.error_class is LlmErrorClass.TIMEOUT
    assert excinfo.value.retryable is True
    assert len(excinfo.value.attempts) == 3
    assert calls["n"] == 3
    assert excinfo.value.meta is not None


def test_lc06_auth_error_is_not_retried(settings) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    client = _client(_live(settings), handler)
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
        )
    assert excinfo.value.error_class is LlmErrorClass.AUTH
    assert excinfo.value.retryable is False
    assert calls["n"] == 1
    assert "密钥" in excinfo.value.message_zh or "API Key" in excinfo.value.message_zh


def test_lc07_invalid_json_is_repaired(settings) -> None:
    replies = iter(["这不是 JSON", _valid_strategy_json()])

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(next(replies))

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert [a.status for a in result.attempts] == ["failed", "ok"]
    assert result.attempts[0].error_class is LlmErrorClass.INVALID_JSON


def test_lc08_persistently_broken_json_fails_after_repairs(settings, tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _chat('{"objective": ""}')

    client = _client(_live(settings, log_dir=tmp_path / "logs"), handler)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
        )
    assert excinfo.value.error_class is LlmErrorClass.SCHEMA_MISMATCH
    # 1 次首轮 + 2 次修复重试（产品约定：最多自动重试 2 次，到上限就如实报错）
    assert len(excinfo.value.attempts) == 3, "1 次失败 + 2 次修复重试"
    # S-08：默认不把模型原文落到 logs/debug，只有显式开同步调试才留档。
    assert not list((tmp_path / "logs" / "debug").glob("*")), "默认不写调试现场"


def test_lc08b_debug_打开时才留调试现场且不含密钥(settings, tmp_path) -> None:
    secret = "sk-debug-secret-123456"

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat('{"objective": ""}')

    client = _client(
        dataclasses.replace(
            settings,
            llm_mode=LlmMode.live,
            api_key=secret,
            debug=True,
            log_dir=tmp_path / "logs",
        ),
        handler,
    )
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    with pytest.raises(LlmError):
        client.generate_json(
            "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
        )
    files = list((tmp_path / "logs" / "debug").glob("*"))
    assert files, "开了 debug 就应该留档"
    body = files[0].read_text(encoding="utf-8")
    assert secret not in body
    assert len(body) < 12_000


def test_lc09_empty_response_is_retried_by_retryable_mapping(settings) -> None:
    replies = iter(["   ", _valid_strategy_json()])

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(next(replies))

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    assert result.attempts[0].error_class is LlmErrorClass.EMPTY_RESPONSE
    assert result.attempts[-1].status == "ok"


def test_lc10_replay_miss_reports_missing_cassette(settings) -> None:
    client = _client(dataclasses.replace(settings, llm_mode=LlmMode.replay), handler=lambda r: _chat("x"))
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
        )
    assert excinfo.value.error_class is LlmErrorClass.CONFIG_MISSING
    assert "录制" in excinfo.value.message_zh
    # 缺带子时必须告诉人"怎么录制"，而不是只说没命中（F-02）
    assert "CREATORFLOW_LLM_CASSETTE_MODE=record" in excinfo.value.message_zh
    assert excinfo.value.retryable is False


def test_lc11_live_record_writes_cassette(settings, tmp_path) -> None:
    cassette_dir = tmp_path / "cassettes"

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(_valid_strategy_json())

    client = _client(
        _live(settings, cassette_dir=cassette_dir, cassette_mode="record", log_dir=tmp_path / "logs"),
        handler,
    )
    result = client.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k1"
    )
    files = list(cassette_dir.glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    saved = json.dumps(payload, ensure_ascii=False)
    assert "sk-test" not in saved, "录制文件不得包含真实密钥"
    assert result.request_hash == files[0].stem


def test_lc12_content_module_routes_to_right_stage(settings) -> None:
    client = _client(settings, handler=lambda request: _chat("x"))
    video = client.generate_json(
        "video_script",
        out_model=ContentOut,
        project=PROJECT,
        sources=SOURCES,
        idempotency_key="c1",
        content_type=ContentType.short_video_script,
    )
    assert video.stage.value == "content"
    assert ContentType.short_video_script.value in video.idempotency_key or video.idempotency_key == "c1"


def test_lc13_thin_content_is_sent_back_for_repair(settings) -> None:
    """字段合规但内容空洞（一句话脚本）必须走修复重试，而不是当成成功。

    这是用户实测 "API 生成出来完全不够详尽" 的直接回归：模型给的内容字段都对，
    只有一两个分镜和一句话正文，旧实现会把它存进库。
    """
    thin = {
        "title": "风筝纹样帆布包｜脚本",
        "body": "这条视频讲清了包多大、能装什么、什么材质、纹样出自哪里。",
        "structured_sections": {
            "shots": [
                {"no": 1, "duration_s": 8, "visual": "展示产品", "vo": "介绍一下这个包", "on_screen": "帆布包"}
            ]
        },
        "claims": [
            {"text": "帆布包主体为 12 安棉帆布", "candidate_source_ids": ["S1"], "claim_kind": "factual"}
        ],
    }
    rich = mock_llm.content_out(PROJECT, SOURCES, ContentType.short_video_script).model_dump()
    replies = iter([json.dumps(thin, ensure_ascii=False), json.dumps(rich, ensure_ascii=False)])

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(next(replies))

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "video_script",
        out_model=ContentOut,
        project=PROJECT,
        sources=SOURCES,
        idempotency_key="k1",
        content_type=ContentType.short_video_script,
        check=lambda data: check_content_detail(data, ContentType.short_video_script),
    )
    assert [a.status for a in result.attempts] == ["failed", "ok"]
    assert result.attempts[0].error_class is LlmErrorClass.SCHEMA_MISMATCH
    assert len(result.data.structured_sections["shots"]) >= 6
    assert len(result.data.body) >= 300


# ── F-02：录制 → 回放闭环（同一请求必须落在同一个哈希键上） ────────────────
def test_lc14_record_then_replay_hits_same_cassette(settings, tmp_path, monkeypatch) -> None:
    """live 录下的带子，replay 用同参数必须命中，且结果一致。

    关键在 `_request_hash` 只取"影响输出的输入"：旧实现把 mode 也算进哈希，
    live 录的键与 replay 算的键永远不同，replay 链路整条失效（F-02）。
    """
    cassette_dir = tmp_path / "cassettes"
    text = _valid_strategy_json()

    def fake_call_live(self, messages, *, request_hash, max_tokens=None, schema=None):
        # 只把网络调用换成固定 payload；录制仍走真实的 _record_cassette，
        # 这样带子文件名 = generate_json 算出的 request_hash，正是要验证的键空间。
        if self.settings.cassette_mode == "record":
            self._record_cassette(request_hash, messages, text, {"usage": {}})
        return _CallResult(text=text, http_status=200)

    monkeypatch.setattr(LLMClient, "_call_live", fake_call_live)

    record_settings = _live(
        settings,
        cassette_dir=cassette_dir,
        cassette_mode="record",
        log_dir=tmp_path / "logs",
    )
    recorder = _client(
        record_settings, handler=lambda request: pytest.fail("record 阶段不应真的发网络请求")
    )
    recorded = recorder.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k-rec"
    )

    files = list(cassette_dir.glob("*.json"))
    assert len(files) == 1, "record 模式应恰好写出一条带子"
    assert files[0].stem == recorded.request_hash
    saved = json.loads(files[0].read_text(encoding="utf-8"))
    assert saved["_meta"]["request_hash"] == recorded.request_hash

    replay_settings = dataclasses.replace(
        record_settings, llm_mode=LlmMode.replay, cassette_mode="replay"
    )
    replayer = _client(
        replay_settings, handler=lambda request: pytest.fail("replay 命中带子时不应发网络请求")
    )
    replayed = replayer.generate_json(
        "strategy", out_model=StrategyOut, project=PROJECT, sources=SOURCES, idempotency_key="k-rep"
    )

    assert replayed.mode == "replay"
    assert replayed.request_hash == recorded.request_hash, "录制与回放必须共用同一个键"
    assert replayed.text == recorded.text
    assert replayed.data == recorded.data
    assert [a.status for a in replayed.attempts] == ["ok"]


# ── F-13：check 抛 KeyError/TypeError 也不能穿透成原始 Python 报错 ──────────
@pytest.mark.parametrize("exc_type", [KeyError, TypeError])
def test_lc15_check_raising_non_valueerror_is_repaired_then_llm_error(
    settings, tmp_path, exc_type
) -> None:
    """业务校验函数里 `data["claims"]` 这类取值会抛 KeyError/TypeError。

    旧实现只捕获 ValueError，异常直接冒到 UI，且尝试记录/落库全丢。
    现在应把它当"可修复的格式失败"重问，最终仍以 LlmError 收口（带 meta 可落库）。
    """
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return _chat(_valid_strategy_json())

    def check(_data: object) -> None:
        raise exc_type("claims")

    client = _client(_live(settings, log_dir=tmp_path / "logs"), handler)
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy",
            out_model=StrategyOut,
            project=PROJECT,
            sources=SOURCES,
            idempotency_key="k1",
            check=check,
        )

    assert excinfo.value.error_class is LlmErrorClass.SCHEMA_MISMATCH
    assert calls["n"] == 3, "1 次首轮 + 2 次修复重试"
    assert len(excinfo.value.attempts) == 3
    assert excinfo.value.meta is not None, "失败必须带 meta，_persist_failure 才能写 prompt_run"
    assert "修复" in excinfo.value.message_zh


# ── F-09 + F-13：shot_no 写 null 走可修复路径，而不是 TypeError ─────────────
def test_lc16_shot_no_null_is_repaired_as_validation_failure(settings) -> None:
    bad = _video_copy_payload([None, 2, 3, 4])
    good = _video_copy_payload([1, 2, 3, 4])
    replies = iter(
        [json.dumps(bad, ensure_ascii=False), json.dumps(good, ensure_ascii=False)]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return _chat(next(replies))

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "video_copy",
        out_model=ContentOut,
        project=PROJECT,
        sources=SOURCES,
        idempotency_key="k1",
        content_type=ContentType.video_copy,
        check=lambda data: check_content_detail(
            data, ContentType.video_copy, expected_shots=4
        ),
    )

    assert [a.status for a in result.attempts] == ["failed", "ok"]
    assert result.attempts[0].error_class is LlmErrorClass.SCHEMA_MISMATCH
    shot_nos = [segment["shot_no"] for segment in result.data.structured_sections["segments"]]
    assert shot_nos == [1, 2, 3, 4]


def test_lc17_invalid_base_url_is_a_config_error_not_a_timeout(settings) -> None:
    """地址漏了 http:// 时 httpx 抛 UnsupportedProtocol：要报配置错并停下，不能当超时重试。"""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不该被调用
        calls["n"] += 1
        return _chat("{}")

    client = _client(
        _live(settings, base_url="api.deepseek.com/v1"), handler
    )
    with pytest.raises(LlmError) as excinfo:
        client.generate_json(
            "strategy",
            out_model=StrategyOut,
            project=PROJECT,
            sources=SOURCES,
            idempotency_key="k1",
        )

    assert excinfo.value.error_class is LlmErrorClass.CONFIG_MISSING
    assert "http://" in excinfo.value.message_zh or "https://" in excinfo.value.message_zh
    assert "api.deepseek.com/v1" in excinfo.value.message_zh
    assert calls["n"] == 0, "地址错误不该发出请求"


