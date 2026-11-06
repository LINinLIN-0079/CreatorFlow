"""信息图谱的纯逻辑测试：不碰数据库、不碰界面。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from services import graph_service as gs


def _claims():
    return [
        {"claim_id": "cl_0000000000000001", "source_id": "S1", "text": "帆布包主体为 12 安棉帆布", "kind": "factual"},
        {"claim_id": "cl_0000000000000002", "source_id": "S1", "text": "尺寸 38cm×34cm×10cm", "kind": "factual"},
        {"claim_id": "cl_0000000000000003", "source_id": "S2", "text": "售价 129 元", "kind": "factual"},
    ]


def test_build_nodes_is_stable_and_limited():
    nodes = gs.build_nodes(_claims())
    assert [n.id[:3] for n in nodes] == ["nd_", "nd_", "nd_"]
    assert len({n.id for n in nodes}) == 3
    assert nodes[0].source_id == "S1"
    # 同样的输入必须给出同样的 id（否则每次建图都会变成新图）
    assert [n.id for n in gs.build_nodes(_claims())] == [n.id for n in nodes]
    assert len(gs.build_nodes(_claims(), limit=2)) == 2


def test_rule_edges_only_connect_same_source():
    nodes = gs.build_nodes(_claims())
    edges = gs.rule_edges(nodes)
    assert len(edges) == 1  # 只有 S1 的两条会互连
    assert edges[0].relation == "same_source"
    assert edges[0].origin == "rule"
    assert {edges[0].from_node, edges[0].to_node} == {nodes[0].id, nodes[1].id}


def test_model_edges_drops_out_of_range_self_and_duplicates():
    nodes = gs.build_nodes(_claims())
    pairs = [
        {"left": 1, "right": 3, "relation": "相关", "note": "价格与规格", "weight": 0.6},
        {"left": 3, "right": 1, "relation": "相关", "weight": 0.6},  # 重复（反向）
        {"left": 2, "right": 2, "relation": "相关", "weight": 0.5},  # 自连
        {"left": 1, "right": 9, "relation": "相关", "weight": 0.5},  # 越界
        {"left": 2, "right": 3, "relation": "胡写的", "weight": 0.5},  # 非法关系名，降级成相关
    ]
    edges = gs.model_edges(nodes, pairs)
    assert len(edges) == 2
    assert all(e.origin == "model" for e in edges)
    assert sorted(e.relation for e in edges) == ["related", "related"]


def test_merge_edges_prefers_model_over_rule():
    nodes = gs.build_nodes(_claims())
    rule = gs.rule_edges(nodes)
    model = gs.model_edges(
        nodes, [{"left": 1, "right": 2, "relation": "相互印证", "weight": 0.9, "note": "数字对得上"}]
    )
    merged = gs.merge_edges(rule, model)
    assert len(merged) == 1
    assert merged[0].origin == "model"
    assert merged[0].relation == "supports"
    assert merged[0].note == "数字对得上"


def test_layout_is_deterministic_and_inside_the_box():
    nodes = gs.build_nodes(_claims())
    edges = gs.rule_edges(nodes) + gs.model_edges(
        nodes, [{"left": 1, "right": 3, "relation": "相关", "weight": 0.5}]
    )
    a = gs.layout(nodes, edges)
    b = gs.layout(nodes, edges)
    assert a == b
    for x, y in a.values():
        assert 20 <= x <= 700
        assert 20 <= y <= 440


def test_search_ranks_by_coverage_then_hits():
    nodes = gs.build_nodes(_claims())
    hits = gs.search(nodes, "帆布包 尺寸")
    assert [n.id for n in hits][0] == nodes[0].id
    only = gs.search(nodes, "售价")
    assert [n.text for n in only] == ["售价 129 元"]
    assert gs.search(nodes, "完全不相关的词") == []


def test_neighbours_are_bidirectional():
    nodes = gs.build_nodes(_claims())
    edges = gs.model_edges(nodes, [{"left": 1, "right": 2, "relation": "相关", "weight": 0.5}])
    first = gs.neighbours(nodes[0].id, edges)
    second = gs.neighbours(nodes[1].id, edges)
    assert first and second
    assert first[0][0] == nodes[1].id
    assert second[0][0] == nodes[0].id


def test_to_rows_and_from_rows_roundtrip():
    nodes = gs.build_nodes(_claims())
    edges = gs.rule_edges(nodes)
    node_rows, edge_rows = gs.to_rows(nodes, edges)
    back_nodes, back_edges = gs.from_rows(node_rows, edge_rows)
    assert back_nodes == list(nodes)
    assert back_edges == list(edges)


class _FakeLlm:
    def __init__(self, links):
        self.links = links
        self.calls = []

    def generate_json(self, module, *, out_model, project, sources, idempotency_key, extra=None, **kw):
        self.calls.append({"module": module, "extra": extra})
        payload = out_model(links=self.links)
        return SimpleNamespace(data=payload, attempts=(object(),), elapsed_ms=12)


def test_suggest_links_turns_model_answer_into_edges():
    nodes = gs.build_nodes(_claims())
    llm = _FakeLlm([{"left": 1, "right": 3, "relation": "说法冲突", "note": "价格口径不同", "weight": 0.9}])
    result = gs.suggest_links(project=SimpleNamespace(id="prj_x"), nodes=nodes, llm=llm)
    assert len(result.edges) == 1
    assert result.edges[0].relation == "conflicts"
    assert result.elapsed_ms == 12
    assert llm.calls[0]["module"] == "graph_links"
    assert "1. " in llm.calls[0]["extra"]["nodes_block"]


def test_suggest_links_needs_two_nodes():
    nodes = gs.build_nodes(_claims())[:1]
    with pytest.raises(gs.GraphError, match="至少要有两条"):
        gs.suggest_links(project=SimpleNamespace(id="prj_x"), nodes=nodes, llm=_FakeLlm([]))


def test_suggest_links_notes_when_model_sees_nothing():
    nodes = gs.build_nodes(_claims())
    result = gs.suggest_links(project=SimpleNamespace(id="prj_x"), nodes=nodes, llm=_FakeLlm([]))
    assert result.edges == []
    assert "没有值得标出的连接" in result.note


def test_rebuild_keeps_model_edges_and_hit_count(settings) -> None:
    """重建图谱不能把模型判定的边和查看次数抹掉（只重建同源规则边）。"""
    from core.enums import ProjectType
    from core.ids import new_id, utcnow
    from core.schemas import Project
    from storage.repository import Repository

    repo = Repository(settings.db_path)
    repo.init()
    now = utcnow()
    project = Project(
        id=new_id("project"),
        name="图谱回归",
        project_type=ProjectType.intangible_heritage,
        created_at=now,
        updated_at=now,
    )
    repo.create_project(project)
    rows = [
        {
            "id": f"nd_{i}",
            "claim_id": None,
            "source_id": "S1",
            "text": f"说法 {i}",
            "kind": "factual",
            "hit_count": 3 if i == 0 else 0,
        }
        for i in range(2)
    ]
    repo.replace_info_graph(
        project.id,
        rows,
        [
            {
                "id": "e_model",
                "from_node": "nd_0",
                "to_node": "nd_1",
                "relation": "supports",
                "weight": 0.8,
                "origin": "model",
                "note": "模型判定",
            }
        ],
    )
    repo.replace_info_graph(project.id, rows, [])
    edges = repo.list_info_edges(project.id)
    nodes = {row["id"]: row for row in repo.list_info_nodes(project.id)}
    assert any(edge["id"] == "e_model" and edge["origin"] == "model" for edge in edges)
    assert nodes["nd_0"]["hit_count"] == 3
