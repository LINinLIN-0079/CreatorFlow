"""core/schemas.py 的契约测试（对应 02 的 SCH 组）。

重点不是"能不能跑"，而是**非法的东西必须被拒**：字段多了、名称为空、状态越界、
主张关联不成立——每一条都要有明确的失败原因。
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from pydantic import ValidationError

from core.enums import (
    ActorType,
    ClaimKind,
    ContentType,
    EventAction,
    ExportFormat,
    IssueCode,
    LinkStatus,
    LlmMode,
    ProjectType,
    ReviewStatus,
    Stage,
    TargetType,
)
from core.ids import ID_PREFIX, from_db_time, new_id, to_db_time, utcnow
from core.schemas import (
    Claim,
    ContentDraft,
    ExportRecord,
    Project,
    PromptRun,
    ReviewEvent,
    SourceDocument,
    StrategyDraft,
    ValidationIssue,
)
from storage.database import SCHEMA_PATH
from tests.factories import (
    make_claim,
    make_content,
    make_event,
    make_export,
    make_prompt_run,
    make_project,
    make_source,
    make_strategy,
)


def test_sch01_project_name_blank_rejected() -> None:
    with pytest.raises(ValidationError, match="项目名称不能为空白"):
        make_project(name="   ")


def test_sch02_project_name_length_boundary() -> None:
    assert make_project(name="名" * 120).name == "名" * 120
    with pytest.raises(ValidationError):
        make_project(name="名" * 121)


def test_sch03_project_name_is_stripped() -> None:
    assert make_project(name="  红叶节传播  ").name == "红叶节传播"


def test_sch04_project_updated_at_before_created_at_rejected() -> None:
    now = utcnow()
    with pytest.raises(ValidationError, match="updated_at"):
        make_project(created_at=now, updated_at=now - timedelta(minutes=1))


def test_sch05_extra_field_rejected() -> None:
    with pytest.raises(ValidationError):
        make_project(unexpected="x")


def test_sch06_enum_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        make_project(project_type="museum")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        make_content("cnt_" + "0" * 16, content_type="banner")  # type: ignore[arg-type]


def test_sch07_source_id_charset_and_length() -> None:
    project = make_project()
    assert make_source(project.id, source_id="S-1_a").source_id == "S-1_a"
    with pytest.raises(ValidationError, match="source_id"):
        make_source(project.id, source_id="S 1")  # 空格
    with pytest.raises(ValidationError, match="source_id"):
        make_source(project.id, source_id="S" * 33)
    # 大小写原样保留：导出要对得上用户写的 ID
    assert make_source(project.id, source_id="s1").source_id == "s1"


def test_sch08_source_content_blank_rejected() -> None:
    project = make_project()
    with pytest.raises(ValidationError, match="正文不能为空白"):
        make_source(project.id, content="  \n ")


def test_sch09_video_requires_shots_but_post_does_not() -> None:
    project = make_project()
    with pytest.raises(ValidationError, match="shots"):
        make_content(project.id, content_type=ContentType.short_video_script, structured_sections={})
    with pytest.raises(ValidationError, match="shots"):
        make_content(
            project.id,
            content_type=ContentType.short_video_script,
            structured_sections={"shots": []},
        )
    post = make_content(project.id, content_type=ContentType.social_post)
    assert "shots" not in post.structured_sections


def test_sch10_content_body_size_limit() -> None:
    project = make_project()
    assert len(make_content(project.id, body="字" * 20_000).body) == 20_000
    with pytest.raises(ValidationError):
        make_content(project.id, body="字" * 20_001)
    with pytest.raises(ValidationError):
        make_content(project.id, body="")


def test_sch11_claim_defaults_to_needs_review() -> None:
    """生成路径不传 review_status 时，默认值只能是 needs_review（§7 步骤 6）。"""
    claim = make_claim("cnt_" + "a" * 16)
    assert claim.review_status is ReviewStatus.needs_review
    assert claim.claim_kind is ClaimKind.factual


def test_sch12_claim_review_status_whitelist() -> None:
    for status in ReviewStatus:
        assert make_claim("cnt_" + "a" * 16, review_status=status).review_status is status
    with pytest.raises(ValidationError):
        make_claim("cnt_" + "a" * 16, review_status="approved")  # type: ignore[arg-type]


def test_sch13_claim_validated_must_subset_candidate() -> None:
    with pytest.raises(ValidationError, match="subset"):
        make_claim("cnt_" + "a" * 16, candidate_source_ids=["S1"], validated_source_ids=["S2"])
    ok = make_claim("cnt_" + "a" * 16, candidate_source_ids=["S1", "S2"], validated_source_ids=["S1"])
    assert ok.validated_source_ids == ["S1"]


def test_sch14_claim_source_ids_deduped_and_ordered() -> None:
    claim = make_claim(
        "cnt_" + "a" * 16,
        candidate_source_ids=[" S2 ", "S1", "S2", "  "],
        validated_source_ids=[],
    )
    assert claim.candidate_source_ids == ["S2", "S1"]


def test_sch15_claim_text_limits() -> None:
    assert len(make_claim("cnt_" + "a" * 16, text="字" * 600).text) == 600
    with pytest.raises(ValidationError):
        make_claim("cnt_" + "a" * 16, text="字" * 601)
    with pytest.raises(ValidationError):
        make_claim("cnt_" + "a" * 16, text="  ")


def test_sch16_strategy_audience_insight_flags_assumption() -> None:
    project = make_project()
    draft = make_strategy(project.id)
    assert draft.audience_insights[0].is_assumption is True
    # 不写 is_assumption 时默认就是"这是假设"，绝不允许被当成结论
    bare = make_strategy(project.id, audience_insights=[{"text": "年轻人爱看短视频"}])
    assert bare.audience_insights[0].is_assumption is True
    with pytest.raises(ValidationError):
        make_strategy(project.id, audience_insights=[{"text": "x", "is_assumption": True, "zzz": 1}])


def test_sch17_review_event_marked_reviewed_needs_after_status() -> None:
    project = make_project()
    with pytest.raises(ValidationError, match="after_status"):
        make_event(project.id, action=EventAction.marked_reviewed, actor_type=ActorType.human)
    ok = make_event(
        project.id,
        action=EventAction.marked_reviewed,
        actor_type=ActorType.human,
        after_status=ReviewStatus.human_confirmed,
    )
    assert ok.after_status == ReviewStatus.human_confirmed


def test_sch18_prompt_run_failed_needs_error_class() -> None:
    project = make_project()
    with pytest.raises(ValidationError, match="error_class"):
        make_prompt_run(project.id, status="failed")
    ok = make_prompt_run(project.id, status="failed", error_class="AUTH")
    assert ok.error_class == "AUTH"


def test_sch19_export_pending_not_greater_than_total() -> None:
    project = make_project()
    with pytest.raises(ValidationError, match="pending_claim_count"):
        make_export(project.id, pending_claim_count=3, total_claim_count=2)
    assert make_export(project.id, pending_claim_count=2, total_claim_count=2).total_claim_count == 2


def test_sch20_ids_carry_registered_prefixes() -> None:
    for kind, prefix in ID_PREFIX.items():
        value = new_id(kind)
        assert re.fullmatch(rf"{prefix}_[0-9a-f]{{16}}", value), value
    assert len({new_id("claim") for _ in range(50)}) == 50
    with pytest.raises(KeyError):
        new_id("unknown")


def test_sch21_time_roundtrip() -> None:
    now = utcnow()
    assert from_db_time(to_db_time(now)) == now.replace(microsecond=0)
    # 手写的、不带时区的时间也要能读
    assert from_db_time("2026-10-29T11:00:00").tzinfo is not None


def test_sch22_every_enum_value_is_in_schema_sql() -> None:
    """枚举与 SQL 的 CHECK 白名单必须逐字一致——两边任何一处改动都要同步。"""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    for enum_cls in (
        ProjectType,
        ContentType,
        ReviewStatus,
        ClaimKind,
        TargetType,
        EventAction,
        ActorType,
        Stage,
        LinkStatus,
        ExportFormat,
        LlmMode,
        IssueCode,
    ):
        for member in enum_cls:
            assert f"'{member.value}'" in sql, f"{enum_cls.__name__}.{member.name} 未出现在 schema.sql"


def test_sch23_frozen_models_are_immutable() -> None:
    project = make_project()
    with pytest.raises(ValidationError):
        project.name = "改个名"  # type: ignore[misc]


def test_sch24_export_expected_types_are_enum_backed() -> None:
    """防止有人把枚举换回裸字符串：类型仍然是枚举成员。"""
    project = make_project()
    assert isinstance(make_source(project.id).source_type.value, str)
    assert isinstance(make_content(project.id).content_type, ContentType)
    assert isinstance(make_export(project.id).export_format, ExportFormat)
    assert isinstance(Project(id=project.id, name="x", project_type=ProjectType.other,
                             created_at=utcnow(), updated_at=utcnow()).project_type, ProjectType)
    assert isinstance(make_prompt_run(project.id).llm_mode, LlmMode)
    assert isinstance(make_claim("cnt_" + "a" * 16).claim_kind, ClaimKind)
    assert isinstance(make_event(project.id).target_type, TargetType)


def test_sch25_validation_issue_codes_are_whitelisted() -> None:
    project = make_project()
    issue = ValidationIssue(
        id=new_id("issue"),
        project_id=project.id,
        content_id=None,
        claim_id=None,
        code=IssueCode.source_id_not_found,
        source_id="S9",
        created_at=utcnow(),
    )
    assert issue.code is IssueCode.source_id_not_found
    with pytest.raises(ValidationError):
        ValidationIssue(
            id=new_id("issue"),
            project_id=project.id,
            code="not_a_code",  # type: ignore[arg-type]
            created_at=utcnow(),
        )


def test_sch26_declared_fields_cover_persistence_columns() -> None:
    """模型字段必须能完整表达一行业务数据（漏字段 = 存不进去或读不回来）。"""
    assert set(ContentDraft.model_fields) >= {
        "id", "project_id", "version", "content_type", "title", "body",
        "structured_sections", "strategy_id", "prompt_run_id", "created_at",
    }
    assert set(StrategyDraft.model_fields) >= {
        "audience_insights", "key_messages", "content_pillars",
        "channel_plan", "execution_checklist", "missing_information",
    }
    assert set(PromptRun.model_fields) >= {
        "prompt_module", "prompt_version", "llm_mode", "request_hash", "idempotency_key",
        "status", "error_class", "response_text",
    }
    assert set(SourceDocument.model_fields) >= {"project_id", "source_id", "is_demo_data"}
    assert set(ReviewEvent.model_fields) >= {"before_text", "after_text", "actor_type", "action"}
    assert set(Claim.model_fields) >= {"candidate_source_ids", "validated_source_ids", "reviewer_note"}
