"""离线演示模式（mock）：不联网、不要密钥，也能把整条流程走完。

这里**不是模型**，是一组确定的规则，用途只有一个：让"导入 → 提取 → 审核 → 图谱 → 导出"
在没有密钥的机器上也能演示，并且让每一条结果都能用原文解释。

规则说明（界面上的横幅也这么写）：
- 机构、地点、人名、时间、数量靠后缀与常见句式识别；
- 引文一律取"包含该实体的那一句"，所以一定能通过 `quote_in_text` 校验；
- 关系只在同一句里出现两个以上实体时生成，避免把无关的东西硬连起来。

它刻意不追求"抽得全"：真实效果必须用 live 模式跑，这一点不能含糊。
"""

from __future__ import annotations

import re
from typing import Any

from core.enums import EntityType, RelationType
from core.llm_io import EntityOut, ExtractOut, RelationOut

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；!?;])|\n+")

_ORG = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9]{2,18}?"
    r"(?:公司|集团|大学|学院|研究院|研究所|博物馆|美术馆|协会|基金会|中心|工作室|委员会|医院|学校|书院|车队|社团))"
)
_PLACE = re.compile(
    r"([\u4e00-\u9fff]{2,10}?(?:省|市|区|县|镇|乡|村|街道|路|广场|景区|公园|山|湖|岛|港))"
)
_PERSON = re.compile(
    r"([\u4e00-\u9fff]{2,3})(?=老师|先生|女士|教授|经理|主任|校长|师傅|同学)"
)

# 只认「姓名 + 身份后缀」这一种写法。早先还认「XXX 说 / 提出」，
# 结果「限公司提出」「民政府表示」都被当成了人物——规则不比模型聪明，少认一点更准。
#
# 名字前面常粘着虚词/动词：「以云水镇」「起点在云水镇」「请王越」。
# 先按词剥（长词优先），再按单字兜一层——只剥到"剩下的仍像一个地名"为止。
_LEAD_WORDS = (
    "起点在", "起点是", "终点在", "位于", "地处", "到达", "前往", "来自",
    "在", "到", "从", "于", "以", "往", "和", "与", "跟", "向", "让", "请",
)
_LEAD_NOISE = "以在到从于往由和与跟向让请我你他她据把将对为是的"
_QUOTED = re.compile(r"《([^》]{2,20})》|「([^」]{2,20})」|“([^”]{2,20})”")
_TIME = re.compile(
    r"(\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?|\d{1,2}\s*月\s*\d{1,2}\s*日|本周[一二三四五六日天]|下周[一二三四五六日天])"
)
_NUMBER = re.compile(r"(\d+(?:\.\d+)?\s*(?:万|亿|个|人|天|小时|分钟|元|次|件|平方米|公里|米))")

_MAX_ENTITIES = 12
_MAX_RELATIONS = 12

_TYPE_OF = {
    "人物": EntityType.person,
    "组织": EntityType.organization,
    "地点": EntityType.place,
    "事件": EntityType.event,
    "概念": EntityType.concept,
    "时间": EntityType.time,
    "数量": EntityType.quantity,
}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _trim(name: str) -> str:
    """去掉名字开头粘上的虚词；剩下的仍不足 2 字就返回空串（丢弃）。"""
    cleaned = name.strip()
    changed = True
    while changed and len(cleaned) > 2:
        changed = False
        for word in _LEAD_WORDS:
            if cleaned.startswith(word) and len(cleaned) - len(word) >= 2:
                cleaned = cleaned[len(word) :]
                changed = True
                break
    while len(cleaned) > 2 and cleaned[0] in _LEAD_NOISE:
        cleaned = cleaned[1:]
    return cleaned if len(cleaned) >= 2 else ""


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text) if part and part.strip()]


def _pick(
    sentence: str,
    pattern: re.Pattern[str],
    etype: EntityType,
    label: str,
    out: dict[str, EntityOut],
    evidence: str,
    order: list[str],
) -> None:
    for match in pattern.finditer(sentence):
        name = _trim(_clean(match.group(1)))
        if not name or name in out or len(order) >= _MAX_ENTITIES:
            continue
        out[name] = EntityOut(
            name=name,
            type=label,
            # 说明留空：引文已经把那句话抄下来了，再写一遍同样的字只是噪音。
            description="",
            aliases=[],
            evidence=evidence,
            confidence=0.62,
        )
        order.append(name)


def _guess_relation(left: str, right: str, left_type: EntityType, right_type: EntityType) -> RelationType:
    if left_type is EntityType.place and right_type is EntityType.organization:
        return RelationType.located_in
    if right_type is EntityType.place and left_type is EntityType.organization:
        return RelationType.located_in
    # 人物只跟组织发生"参与"；人物 ↔ 数字/时间最多算"相关"——
    # 规则层不猜语义，少给一条边比编一条错边强。
    if {left_type, right_type} == {EntityType.person, EntityType.organization}:
        return RelationType.participates
    return RelationType.related


def _analyze(text: str) -> ExtractOut:
    entity_map: dict[str, EntityOut] = {}
    order: list[str] = []
    sentences = _sentences(text)[:40]
    per_sentence: list[tuple[str, list[str]]] = []

    for sentence in sentences:
        evidence = _clean(sentence)[:120]
        if not evidence:
            continue
        before = len(order)
        _pick(sentence, _ORG, EntityType.organization, "组织", entity_map, evidence, order)
        _pick(sentence, _PLACE, EntityType.place, "地点", entity_map, evidence, order)
        _pick(sentence, _PERSON, EntityType.person, "人物", entity_map, evidence, order)
        _pick(sentence, _TIME, EntityType.time, "时间", entity_map, evidence, order)
        # 数字先剔掉日期片段，否则「2026年4月12日」里的「2026年」会被当成数量，
        # 审核页上就多出一条没意义的「2026年」。
        masked = _TIME.sub(" ", sentence)
        _pick(masked, _NUMBER, EntityType.quantity, "数量", entity_map, evidence, order)
        for match in _QUOTED.finditer(sentence):
            if len(order) >= _MAX_ENTITIES:
                break
            name = _trim(_clean(next(group for group in match.groups() if group)))
            if name and name not in entity_map:
                entity_map[name] = EntityOut(
                    name=name,
                    type="概念",
                    description="",
                    evidence=evidence,
                    confidence=0.55,
                )
                order.append(name)
        if len(order) > before:
            per_sentence.append((evidence, order[before:]))

    relations: list[RelationOut] = []
    seen: set[tuple[str, str, str]] = set()
    for evidence, names in per_sentence:
        if len(names) < 2:
            continue
        left = names[0]
        for right in names[1:]:
            rtype = _guess_relation(
                left,
                right,
                _TYPE_OF.get(entity_map[left].type, EntityType.other),
                _TYPE_OF.get(entity_map[right].type, EntityType.other),
            )
            key = (left, right, rtype.value)
            if key in seen:
                continue
            seen.add(key)
            relations.append(
                RelationOut(
                    source=left,
                    target=right,
                    type=rtype.value,
                    description=evidence[:60],
                    evidence=evidence,
                    confidence=0.5,
                )
            )
            if len(relations) >= _MAX_RELATIONS:
                break
        if len(relations) >= _MAX_RELATIONS:
            break

    summary = _clean(sentences[0])[:80] if sentences else "（这段消息没有可读的句子）"
    return ExtractOut(
        summary=summary,
        entities=[entity_map[name] for name in order[:_MAX_ENTITIES]],
        relations=relations,
    )


def synthesize(module: str, *, extra: dict[str, Any] | None = None) -> ExtractOut:
    """按模块产出离线样例。目前只有抽取一个模块。"""
    data = extra or {}
    text = str(data.get("message_text") or "")
    if not text.strip():
        return ExtractOut(summary="（空消息）", entities=[], relations=[])
    if module not in ("extract", "extract_repair"):
        raise KeyError(f"离线演示没有为模块 {module!r} 准备样例")
    return _analyze(text)
