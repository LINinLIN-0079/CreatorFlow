"""确定性校验：引文、端点、去重。

这些断言是产品的底线——模型可以漏，但不能编；而"编没编"是可以用代码判定的。
"""

from __future__ import annotations

from core.llm_io import EntityOut, ExtractOut, RelationOut
from core.validation import merge_key, quote_in_text, validate_extraction

RAW = (
    "青禾文旅发展有限公司提出「慢行环线」方案，起点在云水镇码头。"
    "林岚老师说，云水镇老街全长3.2公里。"
)


def test_quote_must_come_from_text():
    assert quote_in_text("起点在云水镇码头", RAW)
    # 去掉标点与空白后仍然算命中（模型常常复制得少了逗号）
    assert quote_in_text("起点在 云水镇码头。", RAW)
    assert not quote_in_text("门票每人80元", RAW)


def test_short_quote_is_not_evidence():
    assert not quote_in_text("云水", RAW)


def test_entities_merge_by_name():
    payload = ExtractOut(
        entities=[
            EntityOut(name="云水镇", type="地点", aliases=["云水"]),
            EntityOut(name="云水镇", type="地点", aliases=["云水镇码头"]),
        ]
    )
    draft = validate_extraction(payload, RAW)
    assert len(draft.entities) == 1
    assert "云水镇码头" in draft.entities[0].aliases
    assert any(issue.code.value == "duplicate_entity_merged" for issue in draft.issues)


def test_relation_with_unknown_endpoint_is_dropped():
    payload = ExtractOut(
        entities=[EntityOut(name="青禾文旅发展有限公司", type="组织")],
        relations=[
            RelationOut(source="青禾文旅发展有限公司", target="不存在的公司", type="参与")
        ],
    )
    draft = validate_extraction(payload, RAW)
    assert draft.relations == ()
    assert any(issue.code.value == "relation_endpoint_missing" for issue in draft.issues)


def test_relation_can_use_alias():
    payload = ExtractOut(
        entities=[
            EntityOut(name="青禾文旅发展有限公司", type="组织", aliases=["青禾"]),
            EntityOut(name="慢行环线", type="概念"),
        ],
        relations=[RelationOut(source="青禾", target="慢行环线", type="参与")],
    )
    draft = validate_extraction(payload, RAW)
    assert len(draft.relations) == 1
    assert draft.relations[0].from_name == "青禾文旅发展有限公司"


def test_self_loop_dropped():
    payload = ExtractOut(
        entities=[EntityOut(name="云水镇", type="地点")],
        relations=[RelationOut(source="云水镇", target="云水镇", type="相关")],
    )
    draft = validate_extraction(payload, RAW)
    assert draft.relations == ()


def test_fake_quote_is_recorded_but_not_dropped():
    payload = ExtractOut(
        entities=[EntityOut(name="云水镇", type="地点", evidence="这里是编的原文")]
    )
    draft = validate_extraction(payload, RAW)
    assert len(draft.entities) == 1
    assert any(issue.code.value == "quote_not_found" for issue in draft.issues)


def test_unknown_type_falls_back_to_other():
    payload = ExtractOut(entities=[EntityOut(name="某个东西", type="外星科技")])
    draft = validate_extraction(payload, RAW)
    assert draft.entities[0].etype == "other"


def test_merge_key_ignores_punctuation_and_space():
    assert merge_key("云 水镇") == merge_key("云水镇。")


def test_model_written_review_fields_are_rejected():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ExtractOut.model_validate(
            {
                "entities": [{"name": "云水镇", "type": "地点", "review_status": "approved"}],
                "relations": [],
            }
        )


def test_strict_mode_drops_fabricated_quote():
    payload = ExtractOut(
        entities=[
            EntityOut(name="云水镇", type="地点", evidence="起点在云水镇码头"),
            EntityOut(name="不存在的地方", type="地点", evidence="这段字原文里没有"),
        ]
    )
    loose = validate_extraction(payload, RAW)
    strict = validate_extraction(payload, RAW, strict_quotes=True)
    assert len(loose.entities) == 2
    assert [item.name for item in strict.entities] == ["云水镇"]
    assert any("严格模式" in issue.detail for issue in strict.issues)


def test_strict_mode_keeps_entities_without_evidence():
    """严格模式惩罚的是"编引文"，不是"没写引文"。"""
    payload = ExtractOut(entities=[EntityOut(name="云水镇", type="地点", evidence="")])
    strict = validate_extraction(payload, RAW, strict_quotes=True)
    assert len(strict.entities) == 1


def test_strict_mode_drops_fabricated_quote():
    payload = ExtractOut(
        entities=[
            EntityOut(name="云水镇", type="地点", evidence="起点在云水镇码头"),
            EntityOut(name="不存在的地方", type="地点", evidence="这段字原文里没有"),
        ]
    )
    loose = validate_extraction(payload, RAW)
    strict = validate_extraction(payload, RAW, strict_quotes=True)
    assert len(loose.entities) == 2
    assert [item.name for item in strict.entities] == ["云水镇"]
    assert any("严格模式" in issue.detail for issue in strict.issues)


def test_strict_mode_keeps_entities_without_evidence():
    """严格模式惩罚的是"编引文"，不是"没写引文"。"""
    payload = ExtractOut(entities=[EntityOut(name="云水镇", type="地点", evidence="")])
    strict = validate_extraction(payload, RAW, strict_quotes=True)
    assert len(strict.entities) == 1
