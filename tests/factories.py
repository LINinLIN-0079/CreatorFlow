"""合法模型工厂：测试里只改关心的字段，其余都用合规默认值。"""

from __future__ import annotations

from datetime import timedelta

from core.enums import (
    ContentType,
    LinkStatus,
    LlmMode,
    ProjectType,
    ReviewStatus,
    Stage,
    TargetType,
    EventAction,
    ActorType,
    ExportFormat,
    IssueCode,
)
from core.ids import new_id, utcnow
from core.schemas import (
    Claim,
    ClaimSource,
    ContentDraft,
    ExportRecord,
    Project,
    PromptRun,
    ReviewEvent,
    SourceDocument,
    StrategyDraft,
    ValidationIssue,
)


def make_project(**over) -> Project:
    now = utcnow()
    data = {
        "id": new_id("project"),
        "name": "测试项目",
        "project_type": ProjectType.local_tourism,
        "created_at": now,
        "updated_at": now,
    }
    data.update(over)
    return Project(**data)


def make_source(project_id: str, source_id: str = "S1", **over) -> SourceDocument:
    data = {
        "project_id": project_id,
        "source_id": source_id,
        "title": "某县文旅局公开资料",
        "content": "红叶节每年 10 月下旬举办，主会场在石门坊景区。",
        "created_at": utcnow(),
    }
    data.update(over)
    return SourceDocument(**data)


def make_content(
    project_id: str,
    content_type: ContentType = ContentType.social_post,
    version: int = 1,
    **over,
) -> ContentDraft:
    sections: dict = {"hashtags": ["#齐鲁秋色"]}
    if content_type is ContentType.short_video_script:
        sections = {
            "shots": [
                {"no": 1, "duration_s": 3.0, "visual": "满山红叶航拍", "vo": "十月的石门坊"}
            ]
        }
    data = {
        "id": new_id("content"),
        "project_id": project_id,
        "version": version,
        "content_type": content_type,
        "title": "红叶节社交媒体文案",
        "body": "十月的石门坊，红叶正好。这个周末，来齐鲁看一场秋。",
        "structured_sections": sections,
        "created_at": utcnow(),
    }
    data.update(over)
    return ContentDraft(**data)


def make_claim(content_id: str, seq: int = 1, **over) -> Claim:
    now = utcnow()
    data = {
        "id": new_id("claim"),
        "content_id": content_id,
        "seq": seq,
        "text": "红叶节每年 10 月下旬举办",
        "created_at": now,
        "updated_at": now,
    }
    data.update(over)
    return Claim(**data)


def make_link(
    claim_id: str,
    project_id: str,
    source_id: str = "S1",
    link_status: LinkStatus = LinkStatus.validated,
) -> ClaimSource:
    return ClaimSource(
        claim_id=claim_id,
        project_id=project_id,
        source_id=source_id,
        link_status=link_status,
        created_at=utcnow(),
    )


def make_issue(project_id: str, content_id: str | None, code: IssueCode, **over) -> ValidationIssue:
    data = {
        "id": new_id("issue"),
        "project_id": project_id,
        "content_id": content_id,
        "code": code,
        "created_at": utcnow(),
    }
    data.update(over)
    return ValidationIssue(**data)


def make_strategy(project_id: str, version: int = 1, **over) -> StrategyDraft:
    data = {
        "id": new_id("strategy"),
        "project_id": project_id,
        "version": version,
        "objective": "让周边城市年轻人在红叶季到访",
        "audience_insights": [{"text": "18–30 岁，周末短途", "is_assumption": True}],
        "created_at": utcnow(),
    }
    data.update(over)
    return StrategyDraft(**data)


def make_prompt_run(project_id: str, **over) -> PromptRun:
    data = {
        "id": new_id("prompt"),
        "project_id": project_id,
        "stage": Stage.content,
        "prompt_module": "social_post_v1",
        "prompt_version": "v1",
        "llm_mode": LlmMode.mock,
        "request_hash": "0" * 64,
        "idempotency_key": "k1",
        "created_at": utcnow(),
    }
    data.update(over)
    return PromptRun(**data)


def make_event(project_id: str, **over) -> ReviewEvent:
    data = {
        "id": new_id("review"),
        "project_id": project_id,
        "target_type": TargetType.claim,
        "target_id": new_id("claim"),
        "action": EventAction.generated,
        "actor_type": ActorType.ai,
        "created_at": utcnow(),
    }
    data.update(over)
    return ReviewEvent(**data)


def make_export(project_id: str, **over) -> ExportRecord:
    data = {
        "id": new_id("export"),
        "project_id": project_id,
        "export_format": ExportFormat.markdown,
        "file_path": "exports/x.md",
        "pending_claim_count": 1,
        "total_claim_count": 2,
        "created_at": utcnow(),
    }
    data.update(over)
    return ExportRecord(**data)


__all__ = [
    "make_project",
    "make_source",
    "make_content",
    "make_claim",
    "make_link",
    "make_issue",
    "make_strategy",
    "make_prompt_run",
    "make_event",
    "make_export",
    "ReviewStatus",
    "timedelta",
]
