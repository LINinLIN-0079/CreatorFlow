"""导出前脱敏的回归：该藏的藏掉，不该动的别动。"""

from __future__ import annotations

from services.redact_service import placeholder_terms, redact, redact_mapping_text, restore


def test_手机号与身份证被替换():
    text = "联系人 13812345678，身份证 11010119900307123X，报价 129 元。"
    result = redact(text)
    assert "13812345678" not in result.text
    assert "11010119900307123X" not in result.text
    assert "〔手机号1〕" in result.text
    assert "〔身份证1〕" in result.text
    # 业务数字不能被误伤
    assert "129 元" in result.text


def test_同一号码复用同一个占位符():
    text = "客服 13812345678；备用 13812345678。"
    result = redact(text)
    assert result.text.count("〔手机号1〕") == 2
    assert result.count == 1


def test_邮箱与网址里的主机名():
    result = redact("邮箱 market@brand.example.com，接口 http://127.0.0.1:11434/v1")
    assert "market@brand.example.com" not in result.text
    assert "127.0.0.1" not in result.text
    assert "〔邮箱1〕" in result.text and "〔IP1〕" in result.text


def test_自定义词表按原样替换():
    result = redact("甲方是青山乳业，内部代号青竹计划。", extra=("青山乳业", "青竹计划"))
    assert "青山乳业" not in result.text
    assert "青竹计划" not in result.text
    assert result.count == 2


def test_过短的自定义词不替换():
    result = redact("甲方是青山乳业。", extra=("青", ""))
    assert result.text == "甲方是青山乳业。"
    assert result.count == 0


def test_反查表能换回原文():
    text = "联系人 13812345678，邮箱 a@b.com。"
    result = redact(text)
    assert restore(result.text, result.mapping) == text


def test_反查表文本包含占位符与原值():
    result = redact("联系人 13812345678。")
    table = redact_mapping_text(result.mapping)
    assert "反查表" in table
    assert "〔手机号1〕" in table and "13812345678" in table
    assert "不要外发" in table


def test_没有敏感字段时如实说明():
    result = redact("这一版没有联系人信息。")
    assert result.changed is False
    assert placeholder_terms(result.text) == ()
    assert "没有需要脱敏的字段" in redact_mapping_text(result.mapping)


def test_十六位以上订单号按卡号处理():
    result = redact("订单号 6222021234567890123 已发货。")
    assert "6222021234567890123" not in result.text
    assert result.count == 1
