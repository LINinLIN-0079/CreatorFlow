"""端到端：导入 → 提取 → 审核 → 图谱 → 导出。

用 mock 模式跑，不联网。这条链是产品的全部承诺，所以断言写得比一般单测细：
不只测"有结果"，还测"关系没被乱采纳""同名实体在图谱里只有一个""重建后 id 不变"。
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from core.enums import EntityType, ExportFormat, MessageStatus, ReviewStatus
from services import export_service, extract_service, graph_service, review_service
from services.errors import ServiceError
from services.ingest_service import Draft, import_messages


@pytest.fixture()
def extracted(repo, sample_message, llm):
    return extract_service.extract_message(repo, sample_message, llm)


def test_mock_extraction_produces_candidates(repo, sample_message, extracted):
    assert extracted.ok
    assert extracted.entities
    assert repo.get_message(sample_message.id).status is MessageStatus.extracted
    # 模型产出的一律是待审核，没有任何一条自带"已采纳"
    assert all(item.review_status is ReviewStatus.needs_review for item in extracted.entities)
    # 引文必须取自原文
    raw = sample_message.raw_text
    for entity in extracted.entities:
        if entity.evidence:
            assert entity.evidence[:6] in raw.replace("\n", "") or entity.evidence in raw


def test_extraction_is_repeatable_and_replaces_old_candidates(repo, sample_message, llm):
    first = extract_service.extract_message(repo, sample_message, llm)
    second = extract_service.extract_message(repo, sample_message, llm)
    assert len(repo.list_entities(sample_message.id)) == len(second.entities)
    assert len(repo.list_entities(sample_message.id)) == len(first.entities)


def test_relation_cannot_be_approved_before_endpoints(repo, extracted):
    if not extracted.relations:
        pytest.skip("这条样例没有抽到关系")
    with pytest.raises(ServiceError):
        review_service.approve_relation(repo, extracted.relations[0].id)


def test_approve_message_then_graph(repo, sample_message, extracted):
    approved_e, approved_r = review_service.approve_message(repo, sample_message.id)
    assert approved_e == len(extracted.entities)
    assert approved_r == len(extracted.relations)
    assert repo.get_message(sample_message.id).status is MessageStatus.reviewed

    result = graph_service.rebuild(repo)
    assert result.node_count == len(extracted.entities)
    assert result.edge_count == len(extracted.relations)
    assert all(node.id.startswith("nd_") for node in result.nodes)
    assert all(edge.id.startswith("eg_") for edge in result.edges)


def test_rebuild_is_idempotent(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    first = graph_service.rebuild(repo)
    second = graph_service.rebuild(repo)
    assert [node.id for node in first.nodes] == [node.id for node in second.nodes]
    assert [edge.id for edge in first.edges] == [edge.id for edge in second.edges]
    assert repo.graph_counts() == (first.node_count, first.edge_count)


def test_same_entity_across_messages_is_merged(repo, sample_message, llm):
    extract_service.extract_message(repo, sample_message, llm)
    second = import_messages(
        repo,
        [Draft(text="云水镇人民政府确认，云水镇码头停车位增加到120个。", title="第二条")],
    )[0]
    extract_service.extract_message(repo, second, llm)
    review_service.approve_message(repo, sample_message.id)
    review_service.approve_message(repo, second.id)

    result = graph_service.rebuild(repo)
    nodes = [node for node in result.nodes if "云水镇" in node.name]
    assert nodes, "图谱里应该有云水镇"
    assert any(len(node.message_ids) >= 2 for node in nodes)


def test_export_all_formats(repo, settings, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    records = export_service.export_formats(repo, settings, list(ExportFormat))
    assert len(records) == len(ExportFormat)
    for record in records:
        path = Path(record.file_path)
        assert path.is_file()
        assert path.stat().st_size > 0
        assert record.file_sha256

    by_format = {record.export_format: Path(record.file_path) for record in records}
    markdown = by_format[ExportFormat.markdown].read_text(encoding="utf-8")
    assert "# 信息图谱" in markdown
    assert "人工采纳" in markdown

    payload = json.loads(by_format[ExportFormat.json].read_text(encoding="utf-8"))
    assert payload["counts"]["nodes"] == len(payload["nodes"])

    csv_text = by_format[ExportFormat.csv].read_text(encoding="utf-8-sig")
    assert csv_text.splitlines()[0].startswith("记录类型")
    assert "实体" in csv_text

    mermaid = by_format[ExportFormat.mermaid].read_text(encoding="utf-8")
    assert "graph LR" in mermaid

    ET.fromstring(by_format[ExportFormat.graphml].read_text(encoding="utf-8"))

    html_text = by_format[ExportFormat.html].read_text(encoding="utf-8")
    assert "<svg" in html_text and "const DATA" in html_text


def test_export_requires_graph(repo, settings):
    with pytest.raises(ServiceError):
        export_service.export_formats(repo, settings, [ExportFormat.markdown])


def test_export_filename_is_not_overwritten(repo, settings, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    first = export_service.export_formats(repo, settings, [ExportFormat.markdown])[0]
    second = export_service.export_formats(repo, settings, [ExportFormat.markdown])[0]
    assert first.file_path != second.file_path


def test_pending_items_are_not_exported(repo, settings, sample_message, extracted):
    entities = repo.list_entities(sample_message.id)
    assert entities
    review_service.approve_entity(repo, entities[0].id)
    # 其它实体仍是待审
    graph_service.rebuild(repo)
    bundle = export_service.snapshot(repo)
    assert len(bundle.nodes) == 1
    assert bundle.nodes[0].name == repo.get_entity(entities[0].id).name


def test_edited_entity_keeps_id(repo, sample_message, extracted):
    entity = extracted.entities[0]
    updated = review_service.edit_entity(repo, entity.id, name="改写后的名字", etype=EntityType.concept)
    assert updated.id == entity.id
    assert updated.edited is True
    assert repo.get_entity(entity.id).name == "改写后的名字"


def test_export_can_include_full_sources(repo, settings, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    bundle = export_service.snapshot(repo)
    short = export_service.build_markdown(bundle)
    full = export_service.build_markdown(bundle, include_full_sources=True)
    assert len(full) >= len(short)


def test_export_redacts_and_writes_mapping(repo, settings, sample_message, llm):
    extract_service.extract_message(repo, sample_message, llm)
    second = import_messages(
        repo,
        [
            Draft(
                text="青禾文旅发展有限公司的联系电话13800138000，邮箱zhang@example.com。",
                title="联系方式",
            )
        ],
    )[0]
    extract_service.extract_message(repo, second, llm)
    review_service.approve_message(repo, sample_message.id)
    review_service.approve_message(repo, second.id)
    graph_service.rebuild(repo)

    records = export_service.export_formats(
        repo,
        settings,
        [ExportFormat.markdown],
        redact_export=True,
        terms=("青禾",),
    )
    path = Path(records[0].file_path)
    text = path.read_text(encoding="utf-8")
    assert "13800138000" not in text
    assert "zhang@example.com" not in text
    mapping = export_service.mapping_path_for(path)
    assert mapping.is_file()
    mapping_text = mapping.read_text(encoding="utf-8")
    assert "13800138000" in mapping_text


def test_layout_cluster_modes_differ(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    view = graph_service.load(repo)
    graph_service.rebuild(repo)
    view = graph_service.load(repo)
    by_type = graph_service.layout(view.nodes, view.edges, cluster="type")
    by_message = graph_service.layout(view.nodes, view.edges, cluster="message")
    assert set(by_type) == set(by_message)
    assert by_type != by_message


def test_export_can_include_full_sources(repo, settings, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    bundle = export_service.snapshot(repo)
    short = export_service.build_markdown(bundle)
    full = export_service.build_markdown(bundle, include_full_sources=True)
    assert len(full) >= len(short)


def test_export_redacts_and_writes_mapping(repo, settings, sample_message, llm):
    extract_service.extract_message(repo, sample_message, llm)
    second = import_messages(
        repo,
        [
            Draft(
                text="青禾文旅发展有限公司的联系电话13800138000，邮箱zhang@example.com。",
                title="联系方式",
            )
        ],
    )[0]
    extract_service.extract_message(repo, second, llm)
    review_service.approve_message(repo, sample_message.id)
    review_service.approve_message(repo, second.id)
    graph_service.rebuild(repo)

    records = export_service.export_formats(
        repo,
        settings,
        [ExportFormat.markdown],
        redact_export=True,
        terms=("青禾",),
    )
    path = Path(records[0].file_path)
    text = path.read_text(encoding="utf-8")
    assert "13800138000" not in text
    assert "zhang@example.com" not in text
    mapping = export_service.mapping_path_for(path)
    assert mapping.is_file()
    mapping_text = mapping.read_text(encoding="utf-8")
    assert "13800138000" in mapping_text


def test_layout_cluster_modes_differ(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    view = graph_service.load(repo)
    graph_service.rebuild(repo)
    view = graph_service.load(repo)
    by_type = graph_service.layout(view.nodes, view.edges, cluster="type")
    by_message = graph_service.layout(view.nodes, view.edges, cluster="message")
    assert set(by_type) == set(by_message)
    assert by_type != by_message
