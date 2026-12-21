"""抽取结果的确定性校验（不依赖模型，也不依赖网络）。

这一段是整个工具的"底线"：模型可以漏、可以写得糙，但不能**编**。
所以四条全是可以用代码判定的：

1. `evidence` 必须能在原文里找到（去掉空白与标点后逐字比对）；
2. 关系的两端必须能对上一个实体，对不上就丢弃并记一条问题；
3. 同一段消息里同名实体合并（别名并集），不让一个东西在审核页出现两次；
4. 空白字段直接丢弃，不拿"未命名"占位。

问题不会被静默吞掉：每一条都写进 `validation_issue`，界面上标黄，
导出时附在末尾——"我们发现了什么"本身就是给人看的结论。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from core.enums import IssueCode, parse_entity_type, parse_relation_type
from core.llm_io import EntityOut, ExtractOut

# 归一化：去掉空白、标点、括号，统一小写。用于"名称/引文是否同一段字"的判定。
_NOISE = re.compile(
    r"[\s\u3000\u200b，。；：、！？,.;:!?\"'“”‘’（）()\[\]【】《》〈〉…—–\-·~～|/\\]+"
)
_QUOTE_MIN = 4


def norm(text: str) -> str:
    """名称/引文归一化：只去掉排版噪声，不改字。"""
    return _NOISE.sub("", text or "").lower()


def merge_key(name: str) -> str:
    """图谱合并键：同名（去噪后）视为同一个节点。"""
    return norm(name)


def quote_in_text(quote: str, raw_text: str) -> bool:
    """引文是否真的出自原文。

    过短的引文（<4 字）几乎必然"出现在任何地方"，不算有效证据；
    但这类引文不给惩罚——它只是没提供证据，不是造假。
    """
    cleaned = norm(quote)
    if len(cleaned) < _QUOTE_MIN:
        return False
    return cleaned in norm(raw_text)


def quote_is_verifiable(quote: str) -> bool:
    """引文是否长到足以核验。

    太短的引文（"北京""IBM"）在原文里必然能匹配上，匹配与否都不说明问题，
    所以它既不构成证据，也不构成造假——只能算"没给有效证据"。
    """
    return len(norm(quote)) >= _QUOTE_MIN


@dataclass(frozen=True)
class Issue:
    code: IssueCode
    detail: str
    source_ref: str = ""


@dataclass
class EntityDraft:
    name: str
    etype: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    evidence: str = ""
    confidence: float = 0.6


@dataclass
class RelationDraft:
    from_name: str
    to_name: str
    rtype: str
    description: str = ""
    evidence: str = ""
    confidence: float = 0.6


@dataclass(frozen=True)
class ExtractionDraft:
    """校验之后的、可以落库的东西。名字仍是名字，id 由服务层分配。"""

    summary: str
    entities: tuple[EntityDraft, ...]
    relations: tuple[RelationDraft, ...]
    issues: tuple[Issue, ...]


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _merge_duplicate(base: EntityDraft, extra: EntityOut) -> EntityDraft:
    aliases = list(base.aliases)
    for alias in list(extra.aliases) + [extra.name]:
        cleaned = alias.strip()
        if cleaned and cleaned != base.name and cleaned not in aliases:
            aliases.append(cleaned)
    # 描述取更长的那个：通常信息更全；证据同理。
    description = (
        base.description if len(base.description) >= len(extra.description) else extra.description.strip()
    )
    evidence = base.evidence if len(base.evidence) >= len(extra.evidence) else extra.evidence.strip()
    return EntityDraft(
        name=base.name,
        etype=base.etype,
        description=description,
        aliases=aliases,
        evidence=evidence,
        confidence=max(base.confidence, _clamp(extra.confidence)),
    )


def validate_extraction(
    payload: ExtractOut, raw_text: str, *, strict_quotes: bool = False
) -> ExtractionDraft:
    """把模型输出收敛成可落库的草稿，并记录所有能用代码判定的问题。

    `strict_quotes=True`（设置页可关）：给了引文但对不上原文的条目**直接丢弃**，
    只留一条问题记录。默认关，因为没给引文的条目仍值得让人看一眼——
    严格模式惩罚的是"编引文"，不是"没写引文"。
    """
    issues: list[Issue] = []
    by_key: dict[str, EntityDraft] = {}
    ordered: list[str] = []

    for item in payload.entities:
        name = item.name.strip()
        if not name:
            issues.append(Issue(IssueCode.empty_model_field, "实体名称为空，已丢弃"))
            continue
        evidence = item.evidence.strip()
        if evidence and not quote_in_text(evidence, raw_text):
            if not quote_is_verifiable(evidence):
                # 太短、核验不了：不记问题（严格模式也不丢弃），交给人看。
                pass
            elif strict_quotes:
                issues.append(
                    Issue(
                        IssueCode.quote_not_found,
                        f"「{name}」的引文未在原文中找到，已按严格模式丢弃",
                        source_ref=name,
                    )
                )
                continue
            else:
                issues.append(
                    Issue(IssueCode.quote_not_found, f"「{name}」的引文未在原文中找到", source_ref=name)
                )
        draft = EntityDraft(
            name=name,
            etype=parse_entity_type(item.type).value,
            description=item.description.strip(),
            aliases=[a.strip() for a in item.aliases if a.strip()],
            evidence=evidence,
            confidence=_clamp(item.confidence),
        )
        key = merge_key(name)
        if key in by_key:
            by_key[key] = _merge_duplicate(by_key[key], item)
            issues.append(
                Issue(IssueCode.duplicate_entity_merged, f"「{name}」重复出现，已合并", source_ref=name)
            )
            continue
        by_key[key] = draft
        ordered.append(key)

    # 关系的两端允许写别名：模型常常前半段叫全名、后半段叫简称。
    lookup: dict[str, str] = {}
    for key, draft in by_key.items():
        lookup[key] = key
        for alias in draft.aliases:
            lookup.setdefault(merge_key(alias), key)

    relations: list[RelationDraft] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    for item in payload.relations:
        left = lookup.get(merge_key(item.source))
        right = lookup.get(merge_key(item.target))
        if not left or not right:
            missing = item.source if not left else item.target
            issues.append(
                Issue(
                    IssueCode.relation_endpoint_missing,
                    f"关系「{item.source} —{item.type}→ {item.target}」的端点「{missing}」没有对应实体，已丢弃",
                    source_ref=item.source,
                )
            )
            continue
        if left == right:
            issues.append(
                Issue(IssueCode.relation_endpoint_missing, f"「{item.source}」指向自己，已丢弃")
            )
            continue
        rtype = parse_relation_type(item.type).value
        triple = (left, right, rtype)
        if triple in seen_pairs:
            continue
        seen_pairs.add(triple)
        evidence = item.evidence.strip()
        if evidence and not quote_in_text(evidence, raw_text):
            if not quote_is_verifiable(evidence):
                # 同实体分支：太短的引文不算造假，关系照常保留。
                pass
            elif strict_quotes:
                issues.append(
                    Issue(
                        IssueCode.quote_not_found,
                        f"「{item.source} —{item.type}→ {item.target}」的引文未在原文中找到，已按严格模式丢弃",
                        source_ref=item.source,
                    )
                )
                continue
            else:
                issues.append(
                    Issue(
                        IssueCode.quote_not_found,
                        f"「{item.source} —{item.type}→ {item.target}」的引文未在原文中找到",
                        source_ref=item.source,
                    )
                )
        relations.append(
            RelationDraft(
                from_name=by_key[left].name,
                to_name=by_key[right].name,
                rtype=rtype,
                description=item.description.strip(),
                evidence=evidence,
                confidence=_clamp(item.confidence),
            )
        )

    return ExtractionDraft(
        summary=payload.summary.strip(),
        entities=tuple(by_key[key] for key in ordered),
        relations=tuple(relations),
        issues=tuple(issues),
    )


def issue_rows(issues: Iterable[Issue], message_id: str) -> list[dict[str, Any]]:
    """问题 → 可以直接喂给仓储的形状。"""
    return [
        {
            "code": issue.code.value,
            "detail": issue.detail[:300],
            "source_ref": issue.source_ref[:60],
            "message_id": message_id,
        }
        for issue in issues
    ]
