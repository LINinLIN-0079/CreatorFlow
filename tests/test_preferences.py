"""偏好设置：默认值、落盘、坏文件兜底。

这一组的重点不是"能存能读"，而是**手改坏一个键不该毁掉整套设置**：
真实使用中 `settings.json` 很容易被人打开改两笔，字段类型写错是常态。
"""

from __future__ import annotations

import json

from services import preferences


def test_defaults_when_file_missing(tmp_path):
    prefs = preferences.load(tmp_path)
    assert prefs.max_entities == 30
    assert prefs.strict_quotes is True
    assert prefs.export_formats[0].value == "markdown"
    assert prefs.redact_export is True


def test_roundtrip(tmp_path):
    saved = preferences.save(
        tmp_path,
        preferences.Preferences(max_entities=40, graph_cluster="message", redact_terms="客户, 代号"),
    )
    loaded = preferences.load(tmp_path)
    assert loaded == saved
    assert loaded.terms == ("客户", "代号")
    assert (tmp_path / preferences.FILE_NAME).is_file()


def test_partial_invalid_fields_fall_back_individually(tmp_path):
    path = tmp_path / preferences.FILE_NAME
    path.write_text(
        json.dumps(
            {
                "max_entities": 999,  # 不在允许范围
                "graph_cluster": "galaxy",  # 认不出来
                "low_confidence": "high",  # 类型不对
                "strict_quotes": False,  # 合法：应当保留
                "default_formats": ["mermaid", "ttf"],  # 有一个不合法
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    prefs = preferences.load(tmp_path)
    assert prefs.max_entities == 30
    assert prefs.graph_cluster == "type"
    assert prefs.low_confidence == 0.35
    assert prefs.strict_quotes is False
    assert prefs.default_formats == ("mermaid",)


def test_corrupted_json_falls_back(tmp_path):
    (tmp_path / preferences.FILE_NAME).write_text("{not json", encoding="utf-8")
    assert preferences.load(tmp_path) == preferences.default_preferences()


def test_non_object_json_falls_back(tmp_path):
    (tmp_path / preferences.FILE_NAME).write_text("[1,2,3]", encoding="utf-8")
    assert preferences.load(tmp_path) == preferences.default_preferences()


def test_empty_formats_are_replaced_by_defaults(tmp_path):
    prefs = preferences.Preferences(default_formats=()).normalized()
    assert prefs.default_formats == ("markdown", "json", "mermaid")


def test_update_only_touches_given_fields(tmp_path):
    preferences.save(tmp_path, preferences.Preferences(max_entities=40, strict_quotes=False))
    updated = preferences.update(tmp_path, low_confidence=0.5)
    assert updated.max_entities == 40
    assert updated.strict_quotes is False
    assert updated.low_confidence == 0.5


def test_short_terms_are_ignored(tmp_path):
    prefs = preferences.Preferences(redact_terms="A，客户名")
    assert prefs.terms == ("客户名",)
