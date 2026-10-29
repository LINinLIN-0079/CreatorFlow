"""模型可见的输出契约（01 §5.4 / §9）。

这个文件是"模型能写什么"的边界，因此刻意**比领域模型窄**：
- 没有 `review_status` / `reviewer_note` / `validated_source_ids`；
- 没有 id、时间戳、版本号——这些由程序分配；
- `extra="forbid"`，模型多写一个字段就整份作废（`SCHEMA_MISMATCH`），
  而不是"能解析就放行"。宁可重试，也不要悄悄收下模型自封的审核结论。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.enums import ClaimKind


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AudienceInsightOut(_Out):
    text: str = Field(min_length=1, max_length=200)
    is_assumption: bool


class KeyMessageOut(_Out):
    text: str = Field(min_length=1, max_length=200)
    priority: int = Field(ge=1, le=5)


class ContentPillarOut(_Out):
    name: str = Field(min_length=1, max_length=40)
    angle: str = Field(min_length=1, max_length=200)


class ChannelPlanOut(_Out):
    platform: str = Field(min_length=1, max_length=40)
    cadence: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=200)


class ExecutionStepOut(_Out):
    step: str = Field(min_length=1, max_length=120)
    owner: str = Field(default="", max_length=40)
    due_hint: str = Field(default="", max_length=40)


class StrategyOut(_Out):
    objective: str = Field(min_length=1, max_length=400)
    audience_insights: list[AudienceInsightOut] = Field(default_factory=list, max_length=8)
    key_messages: list[KeyMessageOut] = Field(default_factory=list, max_length=6)
    content_pillars: list[ContentPillarOut] = Field(default_factory=list, max_length=6)
    channel_plan: list[ChannelPlanOut] = Field(default_factory=list, max_length=8)
    execution_checklist: list[ExecutionStepOut] = Field(default_factory=list, max_length=12)
    missing_information: list[str] = Field(default_factory=list, max_length=10)


class ClaimOut(_Out):
    text: str = Field(min_length=1, max_length=300)
    evidence_text: str = Field(default="", max_length=300)
    candidate_source_ids: list[str] = Field(default_factory=list, max_length=6)
    claim_kind: ClaimKind = ClaimKind.factual


# 五级景别：预设文档明确禁止"中近景偏特"这类混合表述，所以做成枚举式校验。
SHOT_SIZES: tuple[str, ...] = ("远景", "全景", "中景", "近景", "特写")


class ShotOut(_Out):
    """一个镜头。字段按"编导能照着拍"的最小集设计（见 docs/plan 与本轮预设文档）。

    shot_size 只允许五级景别；timecode 必须能被剪辑软件按秒对齐；
    audio 精确到类型（"轻快钢琴 + 鼓点"），不接受"舒缓音乐"这类模糊词；
    vo 是这一镜的口播，单句短，长内容交给 video_copy（口播稿）承载。
    """

    no: int = Field(ge=1, le=20)
    duration_s: float = Field(gt=0, le=60)
    visual: str = Field(min_length=1, max_length=200)
    vo: str = Field(default="", max_length=200)
    on_screen: str = Field(default="", max_length=80)
    timecode: str = Field(default="", max_length=20)
    shot_size: str = Field(default="", max_length=10)
    audio: str = Field(default="", max_length=80)

    @field_validator("shot_size")
    @classmethod
    def _shot_size_allowed(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and cleaned not in SHOT_SIZES:
            raise ValueError(f"景别只能是 {'/'.join(SHOT_SIZES)} 之一，收到「{cleaned}」")
        return cleaned


class ContentOut(_Out):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=8000)
    structured_sections: dict[str, object] = Field(default_factory=dict)
    claims: list[ClaimOut] = Field(default_factory=list, max_length=20)


class QueryPlanOut(_Out):
    """把"要查什么"翻成检索词。刻意限制条数：一条问题最多三轮检索，避免漫游。"""

    queries: list[str] = Field(min_length=1, max_length=3)


class ResearchBriefOut(_Out):
    """网页正文 → 摘要。只允许抄写正文里的事实，`caveats` 用来放"正文没讲清"的地方。"""

    summary: str = Field(min_length=1, max_length=1200)
    key_points: list[str] = Field(default_factory=list, max_length=8)
    caveats: list[str] = Field(default_factory=list, max_length=8)
    used_ids: list[str] = Field(default_factory=list, max_length=12)


__all__ = [
    "AudienceInsightOut",
    "ChannelPlanOut",
    "ClaimOut",
    "ContentOut",
    "ContentPillarOut",
    "ExecutionStepOut",
    "KeyMessageOut",
    "QueryPlanOut",
    "ResearchBriefOut",
    "ShotOut",
    "StrategyOut",
]
