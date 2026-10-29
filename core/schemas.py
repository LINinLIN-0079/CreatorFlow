"""领域模型（Pydantic v2）。口径来源：`docs/plan/01-technical-design.md` §5.3。

三条铁律：
1. `extra="forbid"`：多一个字段就算错，绝不静默吞掉。
2. `frozen=True`：模型实例不可变，"改"一律等于"新建一版"。
3. `review_status` 的**唯一**写入通道是 `services/review_service.mark_claim`；
   生成流水线构造 `Claim` 时不传该参数，默认值恒为 `needs_review`。
   （`candidate_source_ids` / `validated_source_ids` 是读模型字段，由
   `claim_source` 表派生，不落库——见 01 §5.2 的 `claim_source` 表。）
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    SourceType,
    Stage,
    TargetType,
)

_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_ID_PATTERNS: dict[str, str] = {
    "prj": r"^prj_[0-9a-f]{16}$",
    "src": r"^src_[0-9a-f]{16}$",
    "stg": r"^stg_[0-9a-f]{16}$",
    "cnt": r"^cnt_[0-9a-f]{16}$",
    "clm": r"^clm_[0-9a-f]{16}$",
    "rev": r"^rev_[0-9a-f]{16}$",
    "prm": r"^prm_[0-9a-f]{16}$",
    "exp": r"^exp_[0-9a-f]{16}$",
    "iss": r"^iss_[0-9a-f]{16}$",
}


def as_dict(value: object) -> dict:
    """把「可能是 Pydantic 子模型、也可能是 dict」的子结构统一成 dict。

    领域模型会把 `audience_insights` 这类列表元素校验成子模型，于是渲染层
    如果只认 dict，就会把 `AudienceInsight(text=..., is_assumption=True)`
    的 repr 直接印到界面和导出文件里——这个函数两个地方都要用。
    """

    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump()
    return {"text": str(value)}


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ── 结构化子项（策略里的 6 个 JSON 列、短视频脚本的分镜）──────────────────
class AudienceInsight(_Base):
    text: str = Field(min_length=1)
    is_assumption: bool = True  # 必须显式声明，避免把猜测当结论


class KeyMessage(_Base):
    text: str = Field(min_length=1)
    priority: int = Field(default=1, ge=1, le=5)


class ContentPillar(_Base):
    name: str = Field(min_length=1)
    angle: str = ""


class ChannelPlanItem(_Base):
    platform: str = Field(min_length=1)
    cadence: str = ""
    note: str = ""


class ExecutionStep(_Base):
    step: str = Field(min_length=1)
    owner: str = ""
    due_hint: str = ""


class Shot(_Base):
    no: int = Field(ge=1)
    duration_s: float = Field(gt=0, le=600)
    visual: str = Field(min_length=1)
    vo: str = ""
    on_screen: str = ""


# ── 项目与资料 ──────────────────────────────────────────────────────────
class Project(_Base):
    id: str = Field(pattern=_ID_PATTERNS["prj"])
    name: str = Field(min_length=1, max_length=120)
    project_type: ProjectType
    background: str = ""
    goals: str = ""
    audiences: str = ""
    platforms: str = ""
    tone: str = ""
    content_constraints: str = ""
    created_at: datetime
    updated_at: datetime

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("项目名称不能为空白")
        return stripped

    @model_validator(mode="after")
    def _time_order(self) -> Project:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at 不能早于 created_at")
        return self


class SourceDocument(_Base):
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    source_id: str
    title: str = Field(min_length=1)
    content: str
    source_type: SourceType = SourceType.user_provided
    is_demo_data: bool = False
    created_at: datetime

    @field_validator("source_id")
    @classmethod
    def _check_source_id(cls, value: str) -> str:
        """保留原始大小写（导出要能对上），只校验字符集与长度。"""
        if not _SOURCE_ID_RE.match(value):
            raise ValueError("source_id 只能用 1–32 位字母、数字、下划线或短横线")
        return value

    @field_validator("content")
    @classmethod
    def _non_empty_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("资料来源正文不能为空白")
        return value


# ── 模型调用留痕 ────────────────────────────────────────────────────────
class PromptRun(_Base):
    id: str = Field(pattern=_ID_PATTERNS["prm"])
    project_id: str | None = Field(default=None, pattern=_ID_PATTERNS["prj"])
    stage: Stage
    prompt_module: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_sha256: str = ""
    model_name: str = ""
    llm_mode: LlmMode
    request_hash: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    attempt: int = Field(default=1, ge=1, le=5)
    status: Literal["ok", "failed"] = "ok"
    error_class: str | None = None
    latency_ms: int = Field(default=0, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    response_text: str = ""
    created_at: datetime

    @model_validator(mode="after")
    def _failed_needs_error(self) -> PromptRun:
        if self.status == "failed" and not self.error_class:
            raise ValueError("status=failed 时必须给出 error_class")
        return self


# ── 策略 ────────────────────────────────────────────────────────────────
class StrategyDraft(_Base):
    id: str = Field(pattern=_ID_PATTERNS["stg"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    version: int = Field(ge=1)
    objective: str = Field(min_length=1)
    audience_insights: list[AudienceInsight] = Field(default_factory=list)
    key_messages: list[KeyMessage] = Field(default_factory=list)
    content_pillars: list[ContentPillar] = Field(default_factory=list)
    channel_plan: list[ChannelPlanItem] = Field(default_factory=list)
    execution_checklist: list[ExecutionStep] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    prompt_run_id: str | None = None
    created_at: datetime


# ── 内容与主张 ──────────────────────────────────────────────────────────
class ContentDraft(_Base):
    id: str = Field(pattern=_ID_PATTERNS["cnt"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    version: int = Field(ge=1)
    content_type: ContentType
    title: str = Field(min_length=1)
    body: str = Field(min_length=1, max_length=20_000)
    structured_sections: dict[str, Any] = Field(default_factory=dict)
    strategy_id: str | None = None
    prompt_run_id: str | None = None
    created_at: datetime

    @model_validator(mode="after")
    def _video_needs_shots(self) -> ContentDraft:
        if self.content_type is ContentType.short_video_script:
            shots = self.structured_sections.get("shots")
            if not isinstance(shots, list) or not shots:
                raise ValueError("短视频脚本必须包含非空的 structured_sections['shots']")
        if self.content_type is ContentType.video_copy:
            segments = self.structured_sections.get("segments")
            if not isinstance(segments, list) or not segments:
                raise ValueError("视频文案必须包含非空的 structured_sections['segments']")
        return self


class Claim(_Base):
    id: str = Field(pattern=_ID_PATTERNS["clm"])
    content_id: str = Field(pattern=_ID_PATTERNS["cnt"])
    seq: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=600)
    evidence_text: str = ""
    claim_kind: ClaimKind = ClaimKind.factual
    review_status: ReviewStatus = ReviewStatus.needs_review
    # 以下两个字段是读模型：从 claim_source 表派生，不写入数据库
    candidate_source_ids: list[str] = Field(default_factory=list)
    validated_source_ids: list[str] = Field(default_factory=list)
    reviewer_note: str = ""
    created_at: datetime
    updated_at: datetime

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        """`length(trim(text)) > 0` 的模型侧同款约束：空白不构成一条主张。"""
        if not value.strip():
            raise ValueError("主张文本不能为空白")
        return value

    @field_validator("candidate_source_ids", "validated_source_ids")
    @classmethod
    def _clean_ids(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            cleaned = item.strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return seen

    @model_validator(mode="after")
    def _validated_subset(self) -> Claim:
        extra = set(self.validated_source_ids) - set(self.candidate_source_ids)
        if extra:
            raise ValueError(
                "validated_source_ids must be a subset of candidate_source_ids"
                f"（多出：{sorted(extra)}）"
            )
        return self


class ClaimSource(_Base):
    claim_id: str = Field(pattern=_ID_PATTERNS["clm"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    source_id: str
    link_status: LinkStatus = LinkStatus.candidate
    created_at: datetime

    @field_validator("source_id")
    @classmethod
    def _check_source_id(cls, value: str) -> str:
        if not _SOURCE_ID_RE.match(value):
            raise ValueError("source_id 只能用 1–32 位字母、数字、下划线或短横线")
        return value


# ── 校验问题 ────────────────────────────────────────────────────────────
class ValidationIssue(_Base):
    id: str = Field(pattern=_ID_PATTERNS["iss"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    content_id: str | None = Field(default=None, pattern=_ID_PATTERNS["cnt"])
    claim_id: str | None = Field(default=None, pattern=_ID_PATTERNS["clm"])
    code: IssueCode
    source_id: str = ""
    detail: str = ""
    created_at: datetime


# ── 事件流 ──────────────────────────────────────────────────────────────
class ReviewEvent(_Base):
    id: str = Field(pattern=_ID_PATTERNS["rev"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    target_type: TargetType
    target_id: str = Field(min_length=1)
    target_version: int | None = Field(default=None, ge=1)
    action: EventAction
    before_status: str | None = None
    after_status: str | None = None
    before_text: str | None = None
    after_text: str | None = None
    actor_type: ActorType
    actor_label: str = "local_user"
    note: str = ""
    created_at: datetime

    @model_validator(mode="after")
    def _reviewed_needs_after(self) -> ReviewEvent:
        if self.action is EventAction.marked_reviewed and not self.after_status:
            raise ValueError("action=marked_reviewed 时必须给出 after_status")
        return self


# ── 导出记录 ────────────────────────────────────────────────────────────
class ExportRecord(_Base):
    id: str = Field(pattern=_ID_PATTERNS["exp"])
    project_id: str = Field(pattern=_ID_PATTERNS["prj"])
    export_format: ExportFormat
    file_path: str = Field(min_length=1)
    file_sha256: str = ""
    strategy_version: int | None = Field(default=None, ge=1)
    video_version: int | None = Field(default=None, ge=1)
    copy_version: int | None = Field(default=None, ge=1)
    post_version: int | None = Field(default=None, ge=1)
    pending_claim_count: int = Field(default=0, ge=0)
    total_claim_count: int = Field(default=0, ge=0)
    created_at: datetime

    @model_validator(mode="after")
    def _pending_within_total(self) -> ExportRecord:
        if self.pending_claim_count > self.total_claim_count:
            raise ValueError("pending_claim_count 不能大于 total_claim_count")
        return self
