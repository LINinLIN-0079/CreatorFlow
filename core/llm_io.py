"""模型可见的输出契约。

这个文件是"模型能写什么"的边界，因此刻意**比领域模型窄**：

- 没有 `review_status` / `reviewer_note` / 任何审核结论；
- 没有 id、时间戳、计数——这些由程序分配；
- 实体与关系之间用**名字**互指（模型不会编 id），由程序翻译成真实 id；
- `extra="forbid"`：模型多写一个字段就整份作废（`SCHEMA_MISMATCH`），
  宁可重试一次，也不要悄悄收下模型自封的"这条已核实"。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# 模型常见的同义字段名：它在"抽取"任务里很容易写成 nodes/edges、from/to。
# 这一层只做**字段名**的归一化，语义不变；审核类字段不会出现在白名单里。
_TOP_ALIASES: dict[str, str] = {
    "nodes": "entities",
    "items": "entities",
    "entities_list": "entities",
    "edges": "relations",
    "links": "relations",
    "triples": "relations",
    "relations_list": "relations",
}
_ENTITY_ALIASES: dict[str, str] = {
    "entity": "name",
    "label": "name",
    "title": "name",
    "category": "type",
    "kind": "type",
    "entity_type": "type",
    "summary": "description",
    "desc": "description",
    "quote": "evidence",
    "source_text": "evidence",
    "aka": "aliases",
    "alias": "aliases",
}
_RELATION_ALIASES: dict[str, str] = {
    "from": "source",
    "from_entity": "source",
    "head": "source",
    "to": "target",
    "to_entity": "target",
    "tail": "target",
    "relation": "type",
    "relation_type": "type",
    "predicate": "type",
    "summary": "description",
    "desc": "description",
    "quote": "evidence",
}


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _rename(data: dict[str, Any], aliases: dict[str, str]) -> dict[str, Any]:
    """把别名键换成规范键；规范键已存在时优先保留规范键。"""
    out = dict(data)
    for alias, canonical in aliases.items():
        if canonical in out:
            out.pop(alias, None)
            continue
        value = out.pop(alias, None)
        if value is not None:
            out[canonical] = value
    return out


class EntityOut(_Out):
    """一条实体。`evidence` 必须是原文里逐字出现的一段——服务层会去原文里查。"""

    name: str = Field(min_length=1, max_length=60)
    type: str = Field(default="其他", max_length=12)
    description: str = Field(default="", max_length=300)
    aliases: list[str] = Field(default_factory=list, max_length=6)
    evidence: str = Field(default="", max_length=400)
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        raw = _rename(dict(data), _ENTITY_ALIASES)
        # 有的模型把 aliases 写成字符串；切成列表，别让整份输出作废。
        if isinstance(raw.get("aliases"), str):
            raw["aliases"] = [part.strip() for part in raw["aliases"].replace("；", ",").replace("、", ",").replace(";", ",").split(",") if part.strip()]
        return raw


class RelationOut(_Out):
    """一条关系。source / target 写实体名，服务层负责对上真实实体。"""

    source: str = Field(min_length=1, max_length=60)
    target: str = Field(min_length=1, max_length=60)
    type: str = Field(default="相关", max_length=12)
    description: str = Field(default="", max_length=300)
    evidence: str = Field(default="", max_length=400)
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        return _rename(dict(data), _RELATION_ALIASES)


class ExtractOut(_Out):
    """一条消息的抽取结果。允许实体为空（消息本身可能没有可用的结构化信息）。"""

    summary: str = Field(default="", max_length=300)
    entities: list[EntityOut] = Field(default_factory=list, max_length=40)
    relations: list[RelationOut] = Field(default_factory=list, max_length=60)

    @model_validator(mode="before")
    @classmethod
    def _normalize(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        return _rename(dict(data), _TOP_ALIASES)


__all__ = ["EntityOut", "ExtractOut", "RelationOut"]
