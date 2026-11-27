"""领域模型（Pydantic v2）。

数据流只有一条：

    消息 Message →（模型）→ 候选实体 CandidateEntity / 候选关系 CandidateRelation
                 →（人）→ 审核状态
                 →（录入）→ 图谱节点 GraphNode / 图谱边 GraphEdge

三条铁律（沿用重构前立下的口径，因为这个口径本身就是产品价值）：

1. `extra="forbid"`：多一个字段就算错，绝不静默吞掉。
2. `frozen=True`：实例不可变，"改"一律等于"新建一版"或"走服务层显式更新"。
3. `review_status` 的**唯一**写入通道是 `services.review_service`；
   模型契约（core/llm_io.py）里根本没有这个字段，所以模型无法自封"已核实"。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.enums import (
    ActorType,
    Channel,
    EntityType,
    EventAction,
    ExportFormat,
    LlmMode,
    MessageStatus,
    RelationType,
    ReviewStatus,
    TargetType,
)

_ID_PATTERNS: dict[str, str] = {
    "msg": r"^msg_[0-9a-f]{16}$",
    "ext": r"^ext_[0-9a-f]{16}$",
    "ent": r"^ent_[0-9a-f]{16}$",
    "rel": r"^rel_[0-9a-f]{16}$",
    "nd": r"^nd_[0-9a-f]{16}$",
    "eg": r"^eg_[0-9a-f]{16}$",
    "rev": r"^rev_[0-9a-f]{16}$",
    "exp": r"^exp_[0-9a-f]{16}$",
    "iss": r"^iss_[0-9a-f]{16}$",
}


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ── 消息 ────────────────────────────────────────────────────────────────
class Message(_Base):
    id: str = Field(pattern=_ID_PATTERNS["msg"])
    title: str = Field(default="", max_length=120)
    channel: Channel = Channel.paste
    sender: str = Field(default="", max_length=60)
    sent_at: datetime | None = None
    raw_text: str = Field(min_length=1, max_length=100_000)
    note: str = Field(default="", max_length=500)
    status: MessageStatus = MessageStatus.imported
    created_at: datetime

    @field_validator("raw_text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息正文不能为空白")
        return value

    @model_validator(mode="before")
    @classmethod
    def _fallback_title(cls, data: object) -> object:
        """标题留空时用正文第一行兜底——列表里总要有个能认的东西。

        必须用 `mode="before"`：title 字段声明在 raw_text 之前，
        field_validator 跑到它的时候还看不到正文。
        """
        if not isinstance(data, dict):
            return data
        raw = dict(data)
        title = str(raw.get("title") or "").strip()
        if title:
            return raw
        text = str(raw.get("raw_text") or "").strip()
        first = text.splitlines()[0] if text else ""
        raw["title"] = first[:40] or "未命名消息"
        return raw

    @property
    def preview(self) -> str:
        text = " ".join(self.raw_text.split())
        return text if len(text) <= 60 else f"{text[:60]}…"


# ── 提取（一次模型调用的留痕）──────────────────────────────────────────
class Extraction(_Base):
    id: str = Field(pattern=_ID_PATTERNS["ext"])
    message_id: str = Field(pattern=_ID_PATTERNS["msg"])
    model_name: str = ""
    llm_mode: LlmMode = LlmMode.mock
    prompt_version: str = ""
    entity_count: int = Field(default=0, ge=0)
    relation_count: int = Field(default=0, ge=0)
    status: str = Field(default="ok", pattern="^(ok|failed)$")
    error: str = ""
    summary: str = ""
    attempts: int = Field(default=1, ge=1)
    latency_ms: int = Field(default=0, ge=0)
    created_at: datetime

    @model_validator(mode="after")
    def _failed_needs_error(self) -> Extraction:
        if self.status == "failed" and not self.error:
            raise ValueError("status=failed 时必须给出 error")
        return self


# ── 候选（模型给的，等人拍板）──────────────────────────────────────────
class CandidateEntity(_Base):
    id: str = Field(pattern=_ID_PATTERNS["ent"])
    extraction_id: str = Field(pattern=_ID_PATTERNS["ext"])
    message_id: str = Field(pattern=_ID_PATTERNS["msg"])
    seq: int = Field(default=1, ge=1)
    name: str = Field(min_length=1, max_length=60)
    etype: EntityType = EntityType.other
    aliases: list[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=300)
    evidence: str = Field(default="", max_length=400)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    review_status: ReviewStatus = ReviewStatus.needs_review
    reviewer_note: str = Field(default="", max_length=200)
    edited: bool = False
    created_at: datetime
    updated_at: datetime

    @field_validator("name")
    @classmethod
    def _name_strip(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("实体名称不能为空白")
        return cleaned

    @field_validator("aliases")
    @classmethod
    def _clean_aliases(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            cleaned = str(item).strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return seen


class CandidateRelation(_Base):
    id: str = Field(pattern=_ID_PATTERNS["rel"])
    extraction_id: str = Field(pattern=_ID_PATTERNS["ext"])
    message_id: str = Field(pattern=_ID_PATTERNS["msg"])
    seq: int = Field(default=1, ge=1)
    # 指向 CandidateEntity.id：人改名之后关系仍然指得准，不会因为改了字就断链。
    from_id: str = Field(pattern=_ID_PATTERNS["ent"])
    to_id: str = Field(pattern=_ID_PATTERNS["ent"])
    rtype: RelationType = RelationType.related
    description: str = Field(default="", max_length=300)
    evidence: str = Field(default="", max_length=400)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    review_status: ReviewStatus = ReviewStatus.needs_review
    reviewer_note: str = Field(default="", max_length=200)
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _no_self_loop(self) -> CandidateRelation:
        if self.from_id == self.to_id:
            raise ValueError("关系的两端不能是同一个实体")
        return self


# ── 图谱（人确认之后才进得来）──────────────────────────────────────────
class GraphNode(_Base):
    id: str = Field(pattern=_ID_PATTERNS["nd"])
    key: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=60)
    etype: EntityType = EntityType.other
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    message_ids: list[str] = Field(default_factory=list)
    mention_count: int = Field(default=1, ge=1)
    created_at: datetime
    updated_at: datetime

    @property
    def label(self) -> str:
        return self.name if len(self.name) <= 10 else f"{self.name[:10]}…"


class GraphEdge(_Base):
    id: str = Field(pattern=_ID_PATTERNS["eg"])
    from_node: str = Field(pattern=_ID_PATTERNS["nd"])
    to_node: str = Field(pattern=_ID_PATTERNS["nd"])
    rtype: RelationType = RelationType.related
    description: str = ""
    weight: float = Field(default=0.5, ge=0.0, le=1.0)
    support: int = Field(default=1, ge=1)
    created_at: datetime

    @model_validator(mode="after")
    def _no_self_loop(self) -> GraphEdge:
        if self.from_node == self.to_node:
            raise ValueError("图谱边的两端不能是同一个节点")
        return self


# ── 事件流 ──────────────────────────────────────────────────────────────
class ReviewEvent(_Base):
    id: str = Field(pattern=_ID_PATTERNS["rev"])
    target_type: TargetType
    target_id: str = Field(min_length=1)
    action: EventAction
    before_status: str | None = None
    after_status: str | None = None
    before_text: str | None = None
    after_text: str | None = None
    actor_type: ActorType
    actor_label: str = "local_user"
    note: str = Field(default="", max_length=300)
    created_at: datetime


# ── 导出记录 ────────────────────────────────────────────────────────────
class ExportRecord(_Base):
    id: str = Field(pattern=_ID_PATTERNS["exp"])
    export_format: ExportFormat
    file_path: str = Field(min_length=1)
    file_sha256: str = ""
    node_count: int = Field(default=0, ge=0)
    edge_count: int = Field(default=0, ge=0)
    message_count: int = Field(default=0, ge=0)
    created_at: datetime


def as_dict(value: object) -> dict:
    """把「可能是 Pydantic 子模型、也可能是 dict」的子结构统一成 dict。"""
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump()
    return {"text": str(value)}
