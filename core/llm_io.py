"""模型可见的输出契约（01 §5.4 / §9）。

这个文件是"模型能写什么"的边界，因此刻意**比领域模型窄**：
- 没有 `review_status` / `reviewer_note` / `validated_source_ids`；
- 没有 id、时间戳、版本号——这些由程序分配；
- `extra="forbid"`，模型多写一个字段就整份作废（`SCHEMA_MISMATCH`），
  而不是"能解析就放行"。宁可重试，也不要悄悄收下模型自封的审核结论。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


# 真实模型（DeepSeek 等）写 claims 时经常用自己的一套名字：claim / source_ids，
# 枚举值也会缩写成 "fact"。这些偏差不该让整份内容作废——它们在语义上毫无歧义，
# 所以在这一层做归一化；但 review_status / reviewer_note 这类"审核状态"字段
# 依然禁止出现（extra="forbid" 兜底），那是作品的红线，不能靠宽容处理。
_CLAIM_TEXT_ALIASES = ("claim", "content", "text_", "claim_text", "statement")
_CLAIM_SOURCE_ALIASES = ("source_ids", "sources", "source_id", "supported_by")
_CLAIM_KIND_ALIASES = {
    "fact": "factual",
    "facts": "factual",
    "factual": "factual",
    "事实": "factual",
    "inference": "inference",
    "infer": "inference",
    "推断": "inference",
    "推测": "inference",
    "missing_info": "missing_info",
    "missinginfo": "missing_info",
    "missing": "missing_info",
    "待补": "missing_info",
    "缺信息": "missing_info",
}


class ClaimMappingOut(_Out):
    """一条主张 → 一份或多份资料编号（模型只填候选，核查仍由程序+人做）。"""

    claim_seq: int = Field(ge=1, le=60)
    source_ids: list[str] = Field(default_factory=list, max_length=6)


class ClaimSourceMapOut(_Out):
    mappings: list[ClaimMappingOut] = Field(default_factory=list, max_length=60)


class ClaimOut(_Out):
    text: str = Field(min_length=1, max_length=300)
    evidence_text: str = Field(default="", max_length=300)
    candidate_source_ids: list[str] = Field(default_factory=list, max_length=6)
    claim_kind: ClaimKind = ClaimKind.factual


    @model_validator(mode="before")
    @classmethod
    def _normalize_model_aliases(cls, data: object) -> object:
        """把模型常见的同义字段名与枚举缩写收敛到我们的契约上。"""
        if not isinstance(data, dict):
            return data
        raw = dict(data)

        if "text" not in raw:
            for alias in _CLAIM_TEXT_ALIASES:
                value = raw.get(alias)
                if isinstance(value, str) and value.strip():
                    raw["text"] = value
                    break

        if "candidate_source_ids" not in raw:
            for alias in _CLAIM_SOURCE_ALIASES:
                value = raw.get(alias)
                if isinstance(value, str):
                    raw["candidate_source_ids"] = [value]
                    break
                if isinstance(value, list) and all(isinstance(v, str) for v in value):
                    raw["candidate_source_ids"] = value
                    break

        # 别名键本身要从 dict 里清掉，否则会被 extra="forbid" 判成多余字段；
        # 注意这里只清已知别名，review_status 之类仍然会被拒。
        for alias in _CLAIM_TEXT_ALIASES + _CLAIM_SOURCE_ALIASES:
            raw.pop(alias, None)

        kind = raw.get("claim_kind")
        if isinstance(kind, str):
            mapped = _CLAIM_KIND_ALIASES.get(kind.strip().lower())
            if mapped is not None:
                raw["claim_kind"] = mapped

        return raw


class ClaimExtractOut(_Out):
    """从正文里抽出的、需要人核实的句子（编辑保存后的重新抽取用）。

    与 :class:`ClaimOut` 同构，但**允许空列表**：用户完全可能把正文改成
    口号或抒情，这时"没有新的核对项"就是正确结果，不该逼模型编一条出来。
    """

    claims: list[ClaimOut] = Field(default_factory=list, max_length=12)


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


class ContentGenOut(ContentOut):
    """生成档的内容契约：claims 必填且至少 1 条。

    ContentOut 允许空 claims（导历史数据、手工导入要用），但"让模型生成"时
    必须自带主张——8B 模型会合法地省掉这个可选字段，导出去的稿子就写成
    「0 条待核实」，等于把"没人核对过"藏起来。这里把字段改成必填，
    结构化输出（json_schema）会把它钉进 required，模型绕不过去。
    """

    claims: list[ClaimOut] = Field(min_length=1, max_length=20)


class QueryPlanOut(_Out):
    """把"要查什么"翻成检索词。刻意限制条数：一条问题最多三轮检索，避免漫游。"""

    queries: list[str] = Field(min_length=1, max_length=3)


class ResearchBriefOut(_Out):
    """网页正文 → 摘要。只允许抄写正文里的事实，`caveats` 用来放"正文没讲清"的地方。"""

    summary: str = Field(min_length=1, max_length=1200)
    key_points: list[str] = Field(default_factory=list, max_length=8)
    caveats: list[str] = Field(default_factory=list, max_length=8)
    used_ids: list[str] = Field(default_factory=list, max_length=12)


class SearchDigestItemOut(_Out):
    """一条检索候选整理成的资料。`index` 对应喂进去的候选编号，用来对回标题与链接。"""

    index: int = Field(ge=1, le=20)
    title: str = Field(min_length=1, max_length=60)
    body: str = Field(min_length=1, max_length=800)


class SearchDigestOut(_Out):
    """搜索摘要 → 可入库的资料。只允许改写给出的文字，不许补新事实。"""

    items: list[SearchDigestItemOut] = Field(default_factory=list, max_length=20)


class FactCardOut(_Out):
    """一条资料里能被独立核对的最小事实。

    `quote` 必须是**原文里逐字出现**的一段（服务层会去原文里查，查不到就丢），
    这样"卡"不是模型总结，而是原文里能指出来的一句话。
    """

    source_no: str = Field(min_length=1, max_length=20)
    kind: Literal["数字", "时间", "人名", "机构", "地点", "参数", "结论"]
    subject: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=120)
    quote: str = Field(min_length=2, max_length=200)


class FactCardsOut(_Out):
    """一批资料 → 事实卡。只允许抄，不允许推断；抄不出来就少给几张。"""

    cards: list[FactCardOut] = Field(default_factory=list, max_length=60)


class GapItemOut(_Out):
    """"要讲清这件事，还缺哪类事实"。`why` 说明缺了会怎样，便于人判断要不要补。"""

    topic: str = Field(min_length=1, max_length=40)
    missing: str = Field(min_length=1, max_length=120)
    why: str = Field(min_length=1, max_length=120)


class GraphLinkOut(_Out):
    """两条已确认说法之间的一条连接。只表达"关系"，不新增内容、不改写原文。"""

    left: int = Field(ge=1, le=200)
    right: int = Field(ge=1, le=200)
    relation: Literal["相关", "相互印证", "说法冲突", "补充细节"] = "相关"
    note: str = Field(default="", max_length=120)
    weight: float = Field(default=0.5, ge=0.0, le=1.0)


class GraphLinksOut(_Out):
    links: list[GraphLinkOut] = Field(default_factory=list, max_length=12)


class GapListOut(_Out):
    cards_needed: list[GapItemOut] = Field(default_factory=list, max_length=10)


__all__ = [
    "AudienceInsightOut",
    "ChannelPlanOut",
    "ClaimOut",
    "ContentOut",
    "ContentPillarOut",
    "ExecutionStepOut",
    "FactCardOut",
    "FactCardsOut",
    "GapItemOut",
    "GapListOut",
    "GraphLinkOut",
    "GraphLinksOut",
    "KeyMessageOut",
    "QueryPlanOut",
    "ResearchBriefOut",
    "SearchDigestItemOut",
    "SearchDigestOut",
    "ShotOut",
    "StrategyOut",
]
