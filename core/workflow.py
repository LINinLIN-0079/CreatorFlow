"""生成流水线（01 §6）：把"模型输出"变成"可入库的一张内容草稿"。

流水线里没有任何 IO：不调模型、不写库、不读配置。
这样它才能在测试里被反复、确定地跑，也才能被 `regrade_content()` 复用（P3）。
"""

from __future__ import annotations

from dataclasses import dataclass

from core.enums import ContentType, ProjectType
from core.ids import new_id, utcnow
from core.llm_io import ContentOut, StrategyOut
from core.schemas import (
    AudienceInsight,
    ChannelPlanItem,
    Claim,
    ClaimSource,
    ContentDraft,
    ExecutionStep,
    KeyMessage,
    ContentPillar,
    Project,
    SourceDocument,
    StrategyDraft,
    ValidationIssue,
)
from core.validation import run_validation


class PipelineError(RuntimeError):
    """流水线无法继续（例如内容形状与内容类型不匹配）；消息可直接展示。"""


@dataclass(frozen=True, slots=True)
class PipelineStats:
    fact_claims: int
    with_valid_source: int
    without_source: int
    pending: int
    duplicates_merged: int


@dataclass(frozen=True, slots=True)
class PipelineResult:
    content: ContentDraft
    claims: tuple[Claim, ...]
    links: tuple[ClaimSource, ...]
    issues: tuple[ValidationIssue, ...]
    stats: PipelineStats


def strategy_draft_from_out(
    project_id: str,
    version: int,
    out: StrategyOut,
    *,
    prompt_run_id: str | None = None,
) -> StrategyDraft:
    return StrategyDraft(
        id=new_id("strategy"),
        project_id=project_id,
        version=version,
        objective=out.objective,
        audience_insights=[
            AudienceInsight(text=item.text, is_assumption=item.is_assumption)
            for item in out.audience_insights
        ],
        key_messages=[KeyMessage(text=item.text, priority=item.priority) for item in out.key_messages],
        content_pillars=[ContentPillar(name=item.name, angle=item.angle) for item in out.content_pillars],
        channel_plan=[
            ChannelPlanItem(platform=item.platform, cadence=item.cadence, note=item.note)
            for item in out.channel_plan
        ],
        execution_checklist=[
            ExecutionStep(step=item.step, owner=item.owner, due_hint=item.due_hint)
            for item in out.execution_checklist
        ],
        missing_information=list(out.missing_information),
        prompt_run_id=prompt_run_id,
        created_at=utcnow(),
    )


def _check_content_shape(out: ContentOut, content_type: ContentType) -> None:
    sections = out.structured_sections or {}
    if content_type is ContentType.short_video_script:
        shots = sections.get("shots")
        if not isinstance(shots, list) or not shots:
            raise PipelineError("短视频脚本必须有分镜（structured_sections.shots），模型这次没给出来")
    elif content_type is ContentType.social_post:
        hashtags = sections.get("hashtags")
        if not isinstance(hashtags, list):
            raise PipelineError("社交文案必须给出话题标签（structured_sections.hashtags）")


def content_draft_from_out(
    project_id: str,
    version: int,
    content_type: ContentType,
    out: ContentOut,
    *,
    strategy_id: str | None = None,
    prompt_run_id: str | None = None,
) -> ContentDraft:
    _check_content_shape(out, content_type)
    return ContentDraft(
        id=new_id("content"),
        project_id=project_id,
        version=version,
        content_type=content_type,
        title=out.title,
        body=out.body,
        structured_sections=dict(out.structured_sections),
        strategy_id=strategy_id,
        prompt_run_id=prompt_run_id,
        created_at=utcnow(),
    )


def run_content_pipeline(
    project: Project,
    sources: list[SourceDocument] | tuple[SourceDocument, ...],
    out: ContentOut,
    *,
    content_type: ContentType,
    version: int,
    strategy_id: str | None = None,
    prompt_run_id: str | None = None,
) -> PipelineResult:
    """步骤 0–6 中不涉及 IO 的部分：内容形状 → 主张抽取 → 来源校验 → 去重 → 状态裁决。"""
    draft = content_draft_from_out(
        project.id,
        version,
        content_type,
        out,
        strategy_id=strategy_id,
        prompt_run_id=prompt_run_id,
    )
    known_source_ids = {source.source_id for source in sources}
    validation = run_validation(project.id, draft.id, out.claims, known_source_ids)
    stats = PipelineStats(**validation.stats)
    return PipelineResult(
        content=draft,
        claims=validation.claims,
        links=validation.links,
        issues=validation.issues,
        stats=stats,
    )


def scenario_of(project: Project) -> ProjectType:
    return project.project_type
