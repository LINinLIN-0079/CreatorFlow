"""把资料拆成「事实卡」，再找出「还讲不清什么」。

这是 v0.2 的重心：项目从「生成文案」往「读懂资料」挪。文案谁接 API 都能做，
但**"这条说法出自哪一句原文、两份资料为什么对不上、还缺哪一块"** 是能当场演示
且抄不走的部分。

三条硬约束（写死在这个文件里，上层不用再想）：

1. **卡必须是原文里的句子**。模型给的 `quote` 会回原文里查（去空白后子串匹配），
   查不到就丢卡并记进 `dropped`——这样界面上每张卡都点得回原文，而不是模型印象。
2. **矛盾用代码判，不用模型判**。同一 `subject`（同一件事）出现两个不同 `value`
   就是矛盾，交给模型只会得到"可能是不同口径"这种和稀泥。代码判出来的矛盾
   附上双方原文，让人自己决定。
3. **缺口只许基于已有卡片**。不问"还能补什么"，只问"照现在这些事实，哪句话还写不了"。

失败一律抛中文异常（`FactCardError`），页面直接展示，不出现堆栈。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence
from uuid import uuid4

from core.schemas import Project, SourceDocument

MODULE_CARDS = "fact_cards"
MODULE_GAPS = "fact_gaps"

# 一次最多处理几条资料：本机 8B 塞太多条会开始"跨资料串卡"。
SOURCE_LIMIT = 6
# 一条资料最多几张卡（prompt 里也写了，这里兜一层）。
CARDS_PER_SOURCE = 4
# 正文字符上限：只把开头这一段给模型，避免超长资料挤爆上下文。
SOURCE_CHARS = 2400

_WS = re.compile(r"\s+")


class FactCardError(RuntimeError):
    """提炼失败。文案可直接展示给用户。"""


@dataclass(frozen=True, slots=True)
class FactCard:
    """一张事实卡。`quote` 保证能在 `source_id` 那条资料里逐字找到。"""

    source_id: str
    kind: str
    subject: str
    value: str
    quote: str

    @property
    def key(self) -> str:
        """判矛盾用的归类键：同一件事 = 同 kind + 同 subject（去掉空白与标点）。"""
        subject = re.sub(r"[\s，。、：:；;（）()「」\"']", "", self.subject).lower()
        return f"{self.kind}|{subject}"


@dataclass(frozen=True, slots=True)
class Conflict:
    """两条资料对同一件事给了不同值。`cards` 至少两条。"""

    key: str
    subject: str
    cards: tuple[FactCard, ...]

    @property
    def values(self) -> tuple[str, ...]:
        return tuple(card.value for card in self.cards)


@dataclass(frozen=True, slots=True)
class CardResult:
    cards: tuple[FactCard, ...]
    conflicts: tuple[Conflict, ...]
    attempts: int
    # 模型给了、但原文里查不到的卡（数字就是被丢的条数，便于人判断模型是否在编）
    dropped_quotes: int = 0
    dropped_sources: int = 0

    @property
    def note(self) -> str:
        bits: list[str] = []
        if self.dropped_quotes:
            bits.append(f"{self.dropped_quotes} 张卡因为原文里找不到那句被丢弃")
        if self.dropped_sources:
            bits.append(f"{self.dropped_sources} 张卡引用了不存在的资料编号")
        return "；".join(bits)


@dataclass(frozen=True, slots=True)
class Gap:
    topic: str
    missing: str
    why: str


def _norm(text: str) -> str:
    return _WS.sub("", text)


def _sources_block(sources: Sequence[SourceDocument], limit: int) -> tuple[str, dict[str, SourceDocument]]:
    lines: list[str] = []
    by_id: dict[str, SourceDocument] = {}
    for source in list(sources)[:limit]:
        body = _WS.sub(" ", source.content).strip()
        if len(body) > SOURCE_CHARS:
            body = body[:SOURCE_CHARS] + "……（后文已省略）"
        lines.append(f"{source.source_id}｜{source.title}｜{body}")
        by_id[source.source_id] = source
    return "\n".join(lines), by_id


def extract_cards(
    *,
    project: Project,
    sources: Sequence[SourceDocument],
    llm,
    limit: int = SOURCE_LIMIT,
) -> CardResult:
    """资料 → 事实卡（+ 代码判出来的矛盾）。失败抛 `FactCardError`。"""
    if not sources:
        raise FactCardError("还没有资料：先在 ① 页加一条，再提炼事实。")
    block, by_id = _sources_block(sources, limit)
    if not block:
        raise FactCardError("这批资料都是空的，没有可提炼的正文。")

    from core.llm_io import FactCardsOut  # 放函数里：避免 import 就带上 pydantic 模型树

    try:
        run = llm.generate_json(
            MODULE_CARDS,
            out_model=FactCardsOut,
            project=project,
            sources=tuple(list(sources)[:limit]),
            idempotency_key=f"fact-cards-{uuid4().hex[:12]}",
            extra={"sources_block": block},
        )
    except Exception as exc:
        raise FactCardError(f"提炼失败：{type(exc).__name__}。可以再点一次，或先把资料拆短一点。") from exc

    cards: list[FactCard] = []
    per_source: dict[str, int] = {}
    dropped_quotes = 0
    dropped_sources = 0
    seen: set[tuple[str, str, str]] = set()

    for raw in run.data.cards:
        source = by_id.get(raw.source_no.strip())
        if source is None:
            dropped_sources += 1
            continue
        if per_source.get(source.source_id, 0) >= CARDS_PER_SOURCE:
            continue
        # 关键一步：quote 必须能在原文里找到（两边都去空白，容忍模型多打了空格）
        if _norm(raw.quote) not in _norm(source.content):
            dropped_quotes += 1
            continue
        dedupe = (source.source_id, raw.subject.strip(), raw.value.strip())
        if dedupe in seen:
            continue
        seen.add(dedupe)
        cards.append(
            FactCard(
                source_id=source.source_id,
                kind=raw.kind,
                subject=raw.subject.strip(),
                value=raw.value.strip(),
                quote=" ".join(raw.quote.split()),
            )
        )
        per_source[source.source_id] = per_source.get(source.source_id, 0) + 1

    attempts = len(getattr(run, "attempts", ()) or ()) or 1
    conflicts = detect_conflicts(cards)
    return CardResult(
        cards=tuple(cards),
        conflicts=conflicts,
        attempts=attempts,
        dropped_quotes=dropped_quotes,
        dropped_sources=dropped_sources,
    )


def detect_conflicts(cards: Sequence[FactCard]) -> tuple[Conflict, ...]:
    """同一件事出现两个不同值 → 矛盾。

    「不同值」按去空白/标点后比较，避免 "25 吨" 与 "25吨" 被当成矛盾。
    只有一条卡的 key 不算矛盾；不同资料才算（同一资料内自相矛盾也算，留给下面）。
    """
    groups: dict[str, list[FactCard]] = {}
    for card in cards:
        groups.setdefault(card.key, []).append(card)

    out: list[Conflict] = []
    for key, group in groups.items():
        if len(group) < 2:
            continue
        values = {_norm(card.value).lower() for card in group}
        if len(values) < 2:
            continue
        out.append(Conflict(key=key, subject=group[0].subject, cards=tuple(group)))
    # 有条资料参与得多的排前面：越具体越值得先看
    out.sort(key=lambda c: len({card.source_id for card in c.cards}) * 10 + len(c.cards), reverse=True)
    return tuple(out)


def find_gaps(*, project: Project, cards: Sequence[FactCard], llm, limit: int = 6) -> tuple[Gap, ...]:
    """照着现有事实卡问：哪句话还写不了。失败抛 `FactCardError`。"""
    if not cards:
        raise FactCardError("还没有事实卡：先点「提炼事实」，再找缺口。")

    from core.llm_io import GapListOut

    lines = [f"{card.subject}｜{card.value}｜{card.source_id}｜{card.quote}" for card in list(cards)[:80]]
    try:
        run = llm.generate_json(
            MODULE_GAPS,
            out_model=GapListOut,
            project=project,
            sources=(),
            idempotency_key=f"fact-gaps-{uuid4().hex[:12]}",
            extra={"card_count": str(len(cards)), "cards_block": "\n".join(lines)},
        )
    except Exception as exc:
        raise FactCardError(f"找缺口失败：{type(exc).__name__}。可以再点一次。") from exc

    gaps: list[Gap] = []
    for raw in run.data.cards_needed[:limit]:
        gaps.append(
            Gap(
                topic=raw.topic.strip(),
                missing=raw.missing.strip(),
                why=raw.why.strip(),
            )
        )
    return tuple(gaps)


def cards_fingerprint(cards: Sequence[FactCard]) -> str:
    """卡的指纹：界面用它判断"这批卡还是上一批吗"，避免同一批卡反复重算。"""
    parts = [f"{card.source_id}:{card.subject}:{card.value}" for card in cards]
    return "|".join(parts)
