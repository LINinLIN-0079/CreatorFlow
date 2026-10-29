"""模型写 claims 时的字段别名归一化。

真实反馈（DeepSeek）：脚本生成连续失败，error_class=SCHEMA_MISMATCH，日志里 52 条校验错——
模型把 claims 写成 `{"claim": "...", "source_ids": ["S1"], "claim_kind": "fact"}`，
而我们的契约是 `text / evidence_text / candidate_source_ids / claim_kind`（值 factual）。

这些偏差语义上没有歧义，不该让整份内容作废；但 review_status 这类"审核状态"字段
必须继续被拒（作品红线：模型不许自己标"已核实"）。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.enums import ClaimKind
from core.llm_io import ClaimOut, ContentOut


def test_claim字段别名会被归一化() -> None:
    claim = ClaimOut.model_validate(
        {"claim": "帆布包主体为12安棉帆布。", "source_ids": ["S1"], "claim_kind": "fact"}
    )

    assert claim.text == "帆布包主体为12安棉帆布。"
    assert claim.candidate_source_ids == ["S1"]
    assert claim.claim_kind is ClaimKind.factual


def test_单个source_id字符串也会被收成列表() -> None:
    claim = ClaimOut.model_validate({"text": "售价129元。", "source_id": "S3"})
    assert claim.candidate_source_ids == ["S3"]


@pytest.mark.parametrize(
    ("raw_kind", "expected"),
    [
        ("fact", ClaimKind.factual),
        ("FACTUAL", ClaimKind.factual),
        ("infer", ClaimKind.inference),
        ("推断", ClaimKind.inference),
        ("missing", ClaimKind.missing_info),
        ("待补", ClaimKind.missing_info),
    ],
)
def test_claim_kind同义值会被收敛(raw_kind: str, expected: ClaimKind) -> None:
    claim = ClaimOut.model_validate({"text": "示例主张", "claim_kind": raw_kind})
    assert claim.claim_kind is expected


def test_模型仍不能自己写审核状态() -> None:
    with pytest.raises(ValidationError) as caught:
        ClaimOut.model_validate({"text": "示例主张", "review_status": "human_confirmed"})

    assert "review_status" in str(caught.value)


def test_整份内容里的claims别名一并归一化() -> None:
    payload = {
        "title": "秋日琉璃",
        "body": "一段足够长的正文，用来占位。" * 5,
        "structured_sections": {"hashtags": ["#博山琉璃"]},
        "claims": [
            {"claim": "体验课一场九十分钟", "source_ids": ["S1"], "claim_kind": "fact"},
            {"content": "成品七天可取", "sources": ["S1"]},
        ],
    }

    out = ContentOut.model_validate(payload)

    assert [c.text for c in out.claims] == ["体验课一场九十分钟", "成品七天可取"]
    assert out.claims[1].claim_kind is ClaimKind.factual


def test_缺少主张正文时仍然报错() -> None:
    with pytest.raises(ValidationError):
        ClaimOut.model_validate({"source_ids": ["S1"], "claim_kind": "fact"})
