"""流水线与来源校验（02 的 WF 组）：不碰网络的纯逻辑。

这一组是"引用可追溯"的地基，用例都围绕一件事：
**模型写错来源时，系统留下证据，而不是悄悄改掉或悄悄放过。**
"""

from __future__ import annotations

import pytest

from core.enums import ClaimKind, ContentType, IssueCode, ProjectType, ReviewStatus
from core.llm_io import ClaimOut, ContentOut
from core.workflow import PipelineError, run_content_pipeline
from services import mock_llm
from tests.factories import make_project, make_source

PROJECT = make_project(project_type=ProjectType.local_tourism)
SOURCES = [make_source(PROJECT.id, source_id=f"S{n}") for n in (1, 2, 3)]


def _content(claims, *, content_type=ContentType.social_post, sections=None) -> ContentOut:
    return ContentOut(
        title="测试文案",
        body="正文里提到了一些需要核对的事实。",
        structured_sections=sections if sections is not None else {"hashtags": ["#测试"]},
        claims=claims,
    )


def _run(out, content_type=ContentType.social_post, version=1):
    return run_content_pipeline(
        PROJECT, SOURCES, out, content_type=content_type, version=version, strategy_id=None
    )


def test_wf01_mock_output_becomes_draft_with_all_claims_pending() -> None:
    out = mock_llm.content_out(PROJECT, SOURCES, ContentType.social_post)
    result = _run(out)
    assert result.content.content_type is ContentType.social_post
    assert result.claims, "mock 输出应当带主张"
    assert all(c.review_status is ReviewStatus.needs_review for c in result.claims)
    assert all(c.validated_source_ids for c in result.claims if c.claim_kind is not ClaimKind.missing_info)
    assert result.stats.pending == len(result.claims)


def test_wf02_unknown_source_is_reported_not_silently_dropped() -> None:
    out = _content([ClaimOut(text="古镇每天限流 3000 人", candidate_source_ids=["S9"])])
    result = _run(out)
    codes = {issue.code for issue in result.issues}
    assert IssueCode.source_id_not_found in codes
    assert IssueCode.claim_without_source in codes
    claim = result.claims[0]
    assert claim.candidate_source_ids == ["S9"], "模型原文要保留，便于人工核对"
    assert claim.validated_source_ids == []
    assert claim.review_status is ReviewStatus.needs_review


def test_wf03_malformed_source_id_is_classified_separately() -> None:
    out = _content([ClaimOut(text="门票 40 元", candidate_source_ids=["S 1 / 票价"])])
    result = _run(out)
    assert IssueCode.source_id_malformed in {issue.code for issue in result.issues}
    assert result.claims[0].validated_source_ids == []


def test_wf04_duplicate_claims_merge_and_links_follow() -> None:
    out = _content(
        [
            ClaimOut(text="门票 40 元。", candidate_source_ids=["S1"]),
            ClaimOut(text="门票  40 元", candidate_source_ids=["S2"]),
        ]
    )
    result = _run(out)
    assert len(result.claims) == 1
    merged = result.claims[0]
    assert merged.seq == 1
    assert set(merged.validated_source_ids) == {"S1", "S2"}
    assert IssueCode.duplicate_claim_merged in {issue.code for issue in result.issues}
    assert result.stats.duplicates_merged == 1
    assert {link.source_id for link in result.links} == {"S1", "S2"}


def test_wf05_missing_info_claim_does_not_need_source() -> None:
    out = _content(
        [ClaimOut(text="具体开放时间以景区公告为准", candidate_source_ids=[], claim_kind=ClaimKind.missing_info)]
    )
    result = _run(out)
    assert IssueCode.claim_without_source not in {issue.code for issue in result.issues}
    assert result.stats.fact_claims == 0
    assert result.claims[0].review_status is ReviewStatus.needs_review


def test_wf06_video_requires_shots() -> None:
    out = _content([], content_type=ContentType.short_video_script, sections={"hashtags": ["#x"]})
    with pytest.raises(PipelineError) as excinfo:
        _run(out, content_type=ContentType.short_video_script)
    assert "分镜" in str(excinfo.value)


def test_wf07_social_requires_hashtags() -> None:
    out = _content([], content_type=ContentType.social_post, sections={"shots": []})
    with pytest.raises(PipelineError) as excinfo:
        _run(out)
    assert "标签" in str(excinfo.value)


def test_wf08_stats_match_claims() -> None:
    out = _content(
        [
            ClaimOut(text="有来源的事实", candidate_source_ids=["S1"]),
            ClaimOut(text="没来源的事实", candidate_source_ids=["S404"]),
            ClaimOut(text="待补充信息", candidate_source_ids=[], claim_kind=ClaimKind.missing_info),
        ]
    )
    result = _run(out)
    stats = result.stats
    assert stats.fact_claims == 2
    assert stats.with_valid_source == 1
    assert stats.without_source == 1
    assert stats.pending == 3


def test_wf09_draft_keeps_trace_fields() -> None:
    out = mock_llm.content_out(PROJECT, SOURCES, ContentType.short_video_script)
    result = run_content_pipeline(
        PROJECT,
        SOURCES,
        out,
        content_type=ContentType.short_video_script,
        version=7,
        strategy_id="stg_0123456789abcdef",
        prompt_run_id="prm_0123456789abcdef",
    )
    assert result.content.version == 7
    assert result.content.strategy_id == "stg_0123456789abcdef"
    assert result.content.prompt_run_id == "prm_0123456789abcdef"
    assert isinstance(result.content.structured_sections["shots"], list)


def test_wf10_no_claims_is_allowed() -> None:
    result = _run(_content([]))
    assert result.claims == ()
    assert result.stats.fact_claims == 0
