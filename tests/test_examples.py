"""示例资料契约（对应 02 的 EX 组）。

这里断言的不是"示例写得好不好看"，而是三件会直接影响比赛陈述的事：
1. 三个场景的入参结构完全等价 —— 支撑"一套引擎、三个场景"；
2. 示例资料永远带 `is_demo_data=1` —— 支撑"未核验内容不得包装成真实成效"；
3. 示例能真落库、能读回 —— 支撑"三示例走同一工作流"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from config.settings import ROOT
from core.schemas import Project, SourceDocument
from services.example_service import (
    EXAMPLES_DIR,
    ExampleError,
    example_keys,
    list_examples,
    load_example,
    load_into_repo,
)

EXPECTED_KEYS = ["cultural_product", "intangible_heritage", "local_tourism"]


def test_ex01_three_examples_exist_and_parse() -> None:
    assert example_keys() == EXPECTED_KEYS
    specs = list_examples()
    assert [spec.key for spec in specs] == EXPECTED_KEYS
    for spec in specs:
        assert isinstance(spec.project, Project)
        assert spec.project.id.startswith("prj_")
        assert spec.sources and all(isinstance(s, SourceDocument) for s in spec.sources)
        assert spec.project.project_type.value == spec.key


def test_ex02_every_source_is_marked_demo_and_disclaimed() -> None:
    for spec in list_examples():
        assert spec.disclaimer.strip(), f"{spec.key} 缺免责说明"
        assert "演示" in spec.disclaimer, f"{spec.key} 的免责说明没讲清是演示数据"
        assert all(source.is_demo_data is True for source in spec.sources), spec.key
        # 演示标记不能靠 JSON 自觉：文件里若写了 is_demo_data=0，装载器也必须改写
        raw = json.loads((EXAMPLES_DIR / f"{spec.key}.json").read_text(encoding="utf-8"))
        for item in raw["sources"]:
            assert "is_demo_data" not in item, "JSON 不应自行声明真实性，由装载器统一置 True"


def test_ex03_pipeline_input_shape_is_identical_across_scenarios() -> None:
    project_key_sets: set[frozenset[str]] = set()
    for spec in list_examples():
        payload = spec.pipeline_input()
        assert set(payload) == {"project", "sources", "known_source_ids"}
        assert isinstance(payload["project"], Project)
        assert isinstance(payload["sources"], list)
        assert all(isinstance(item, SourceDocument) for item in payload["sources"])
        assert payload["known_source_ids"] == {s.source_id for s in spec.sources}
        project_key_sets.add(frozenset(spec.project.model_dump()))
    assert len(project_key_sets) == 1, "三个场景的 Project 字段集必须一致，否则工作流就得按场景分叉"


def test_ex04_unknown_key_error_is_actionable() -> None:
    with pytest.raises(ExampleError) as excinfo:
        load_example("no_such_scene")
    message = str(excinfo.value)
    assert "找不到示例" in message
    assert "intangible_heritage" in message, "报错要列出可用示例，而不是只说找不到"


def test_ex05_source_ids_are_unique_and_well_formed() -> None:
    for spec in list_examples():
        ids = [source.source_id for source in spec.sources]
        assert len(ids) == len(set(ids)), f"{spec.key} 有重复 source_id"
        for source in spec.sources:
            assert source.source_id[0] == "S"
            assert source.source_id[1:].isdigit(), "示例统一用 S1/S2/S3，方便人工对话与截图"


def test_ex06_examples_load_into_repo(repo) -> None:
    for spec in list_examples():
        project = load_into_repo(spec, repo)
        assert repo.get_project(project.id).name == spec.project.name
        stored = repo.list_sources(project.id)
        assert len(stored) == len(spec.sources)
        assert all(s.is_demo_data for s in stored)
        assert repo.source_ids(project.id) == {s.source_id for s in spec.sources}


def _write_broken_example(directory: Path, mutate) -> None:  # noqa: ANN001
    raw = json.loads((EXAMPLES_DIR / "local_tourism.json").read_text(encoding="utf-8"))
    mutate(raw)
    (directory / "local_tourism.json").write_text(
        json.dumps(raw, ensure_ascii=False), encoding="utf-8"
    )


def test_ex07_malformed_files_are_rejected_with_reason(tmp_path, monkeypatch) -> None:
    cases = [
        ("missing", lambda raw: raw["project"].pop("goals"), "缺少字段 goals"),
        ("typo", lambda raw: raw["project"].__setitem__("goals_typo", "x"), "未知字段 goals_typo"),
        ("mismatch", lambda raw: raw["project"].__setitem__("project_type", "cultural_product"), "不一致"),
        ("dup_source", lambda raw: raw["sources"].append(raw["sources"][0]), "重复"),
        ("no_disclaimer", lambda raw: raw.__setitem__("disclaimer", " "), "disclaimer"),
    ]
    for name, mutate, expected in cases:
        case_dir = tmp_path / name
        case_dir.mkdir()
        _write_broken_example(case_dir, mutate)
        monkeypatch.setattr("services.example_service.EXAMPLES_DIR", case_dir)
        with pytest.raises(ExampleError) as excinfo:
            load_example("local_tourism")
        assert expected in str(excinfo.value), f"{name} 的报错没说清原因：{excinfo.value}"


def test_ex08_examples_dir_is_inside_repo() -> None:
    assert EXAMPLES_DIR == ROOT / "examples"
    assert (ROOT / "examples" / "intangible_heritage.json").is_file()
    # 示例是入库资产：必须落在 data/ 这类运行期目录之外
    assert "data" not in EXAMPLES_DIR.parts
