"""信息图谱：把「已人工确认」的说法连成一张网。

设计上的三条硬规则：

1. **只收人确认过的**。待核实与已驳回的说法不进图——图谱是"可以拿去用"的清单，
   不是"模型说过的话"的清单。
2. **连接分两层**：`rule` 层的连接（同一份资料里的两条）不需要模型，随时可算；
   `model` 层的连接（同类 / 因果 / 对立 / 补充）必须由模型给出，并标注它给的强度。
3. **不自动改写事实**。模型只能说"这两条有关系"，不能新增节点、不能改文字。

图谱每次整建，因为节点的来源（claim 的审核状态）随时会变。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Sequence
from uuid import uuid4

from core.enums import ReviewStatus
from core.ids import new_id
from core.llm_io import GraphLinksOut
from services.errors import ServiceError

MAX_NODES = 60
MAX_LINK_PAIRS = 40
RELATIONS = ("same_source", "related", "supports", "conflicts", "extends")
# 模型按中文作答（prompt 里就要求它说「说法冲突」），这里统一翻成内部码。
LABEL_TO_RELATION = {
    "同一份资料": "same_source",
    "相关": "related",
    "相互印证": "supports",
    "说法冲突": "conflicts",
    "补充细节": "extends",
}
RELATION_LABEL = {
    "same_source": "同一份资料",
    "related": "相关",
    "supports": "相互印证",
    "conflicts": "说法冲突",
    "extends": "补充细节",
}


class GraphError(Exception):
    """图谱相关的中文错误。"""


@dataclass(frozen=True)
class GraphNode:
    id: str
    claim_id: str
    source_id: str
    text: str
    kind: str
    hit_count: int = 0

    @property
    def label(self) -> str:
        return self.text if len(self.text) <= 24 else f"{self.text[:24]}…"


@dataclass(frozen=True)
class GraphEdge:
    id: str
    from_node: str
    to_node: str
    relation: str
    weight: float
    origin: str
    note: str = ""

    @property
    def label(self) -> str:
        return RELATION_LABEL.get(self.relation, self.relation)


def _short_hash(*parts: str) -> str:
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()
    return digest[:12]


def confirmed_claims(repo, project_id: str) -> list[dict[str, Any]]:
    """取出这个项目里所有「已人工确认」的主张，按内容版本分组。"""
    rows: list[dict[str, Any]] = []
    for content in repo.list_contents(project_id):
        for claim in repo.claims_for_content(content.id):
            if claim.review_status is not ReviewStatus.human_confirmed:
                continue
            links = repo.claim_links(claim.id)
            rows.append(
                {
                    "claim_id": claim.id,
                    "content_id": content.id,
                    "text": claim.text,
                    "kind": claim.claim_kind.value,
                    "source_id": links[0].source_id if links else "",
                }
            )
    rows.sort(key=lambda item: item["claim_id"])
    return rows


def build_nodes(claims: Sequence[dict[str, Any]], limit: int = MAX_NODES) -> list[GraphNode]:
    nodes: list[GraphNode] = []
    for claim in claims[:limit]:
        nodes.append(
            GraphNode(
                id=f"nd_{_short_hash(claim['claim_id'])}",
                claim_id=claim["claim_id"],
                source_id=claim.get("source_id", ""),
                text=claim["text"],
                kind=claim.get("kind", "factual"),
            )
        )
    return nodes


def rule_edges(nodes: Sequence[GraphNode]) -> list[GraphEdge]:
    """规则层：同一份资料里的两条说法连起来（不需要模型，随时可算）。"""
    by_source: dict[str, list[GraphNode]] = defaultdict(list)
    for node in nodes:
        if node.source_id:
            by_source[node.source_id].append(node)

    edges: list[GraphEdge] = []
    for source_id, group in by_source.items():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                edges.append(
                    GraphEdge(
                        id=f"eg_{_short_hash(a.id, b.id, 'same_source')}",
                        from_node=a.id,
                        to_node=b.id,
                        relation="same_source",
                        weight=0.4,
                        origin="rule",
                        note=f"都出自 {source_id}",
                    )
                )
    return edges


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def model_edges(
    nodes: Sequence[GraphNode],
    pairs: Iterable[dict[str, Any]],
    limit: int = MAX_LINK_PAIRS,
) -> list[GraphEdge]:
    """把模型给的「第 i 条 ↔ 第 j 条」翻成边。下标越界、自连、重复一律丢弃。"""
    edges: list[GraphEdge] = []
    seen: set[tuple[str, str]] = set()
    for item in list(pairs)[:limit]:
        try:
            left = int(item["left"])
            right = int(item["right"])
        except (KeyError, TypeError, ValueError):
            continue
        if left == right or not (1 <= left <= len(nodes) and 1 <= right <= len(nodes)):
            continue
        relation = str(item.get("relation") or "related")
        relation = LABEL_TO_RELATION.get(str(relation), str(relation))
        if relation not in RELATIONS:
            relation = "related"
        a, b = nodes[left - 1], nodes[right - 1]
        key = (min(a.id, b.id), max(a.id, b.id), relation)
        if key in seen:
            continue
        seen.add(key)
        try:
            weight = float(item.get("weight", 0.5))
        except (TypeError, ValueError):
            weight = 0.5
        note = str(item.get("note") or "")[:120]
        edges.append(
            GraphEdge(
                id=f"eg_{_short_hash(a.id, b.id, relation)}",
                from_node=a.id,
                to_node=b.id,
                relation=relation,
                weight=min(1.0, max(0.0, weight)),
                origin="model",
                note=note,
            )
        )
    return edges


def merge_edges(*groups: Sequence[GraphEdge]) -> list[GraphEdge]:
    """合并多层边：同一对节点只留一条——模型给的优先，同源则取权重高的。

    不按 relation 再分层，否则一对节点之间会画出两条平行线，图上看着像两条不同的关系。
    """
    best: dict[tuple[str, str], GraphEdge] = {}
    for group in groups:
        for edge in group:
            key = (min(edge.from_node, edge.to_node), max(edge.from_node, edge.to_node))
            current = best.get(key)
            if current is None:
                best[key] = edge
                continue
            if current.origin == "rule" and edge.origin == "model":
                best[key] = edge
            elif current.origin == edge.origin and edge.weight > current.weight:
                best[key] = edge
    return list(best.values())


# ── 布局：环形 + 两次松弛，纯 Python，确定性（同输入同图） ──────────────
def layout(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    width: float = 720.0,
    height: float = 460.0,
) -> dict[str, tuple[float, float]]:
    """按资料来源分簇排布：同源的点围成一圈，簇与簇摊开在画布上。

    为什么不用力导向：说法一多（30 条以上）边就把所有点吸到中心糊成一团，
    而"哪几条出自同一份资料"恰恰是这张图最该一眼看出来的结构。
    """
    count = len(nodes)
    if count == 0:
        return {}
    if count == 1:
        return {nodes[0].id: (width / 2, height / 2)}

    groups: dict[str, list[GraphNode]] = {}
    for node in nodes:
        groups.setdefault(node.source_id or "未挂来源", []).append(node)

    keys = sorted(groups)
    cols = 2 if len(keys) <= 4 else 3
    rows = max(1, math.ceil(len(keys) / cols))
    cell_w = width / cols
    cell_h = height / rows

    positions: dict[str, tuple[float, float]] = {}
    for index, key in enumerate(keys):
        col, row = index % cols, index // cols
        cx = cell_w * (col + 0.5)
        cy = cell_h * (row + 0.5)
        members = groups[key]
        if len(members) == 1:
            positions[members[0].id] = (cx, cy)
            continue
        ring = min(cell_w, cell_h) * 0.34 + 4.0 * min(len(members), 10)
        for order, node in enumerate(members):
            angle = (2 * math.pi * order / len(members)) - math.pi / 2
            positions[node.id] = (
                cx + ring * math.cos(angle),
                cy + ring * math.sin(angle),
            )

    # 只让模型判定的边参与轻微松弛：同源边本来就是簇内关系，不需要再拉。
    model_edges_only = [edge for edge in edges if edge.origin == "model"]
    for _ in range(10):
        for edge in model_edges_only:
            a = positions.get(edge.from_node)
            b = positions.get(edge.to_node)
            if not a or not b:
                continue
            dx, dy = b[0] - a[0], b[1] - a[1]
            distance = math.hypot(dx, dy) or 1.0
            pull = 0.006 * (distance - 160.0)
            ax, ay = a[0] + dx / distance * pull, a[1] + dy / distance * pull
            bx, by = b[0] - dx / distance * pull, b[1] - dy / distance * pull
            positions[edge.from_node] = (min(width - 46, max(46, ax)), min(height - 40, max(40, ay)))
            positions[edge.to_node] = (min(width - 46, max(46, bx)), min(height - 40, max(40, by)))
    return positions


def layout_ring(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    width: float = 720.0,
    height: float = 460.0,
) -> dict[str, tuple[float, float]]:
    count = len(nodes)
    if count == 0:
        return {}
    if count == 1:
        return {nodes[0].id: (width / 2, height / 2)}

    cx, cy = width / 2, height / 2
    radius = min(width, height) * 0.36
    positions: dict[str, tuple[float, float]] = {}
    for index, node in enumerate(nodes):
        angle = (2 * math.pi * index / count) - math.pi / 2
        positions[node.id] = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))

    # 两次轻量松弛：把相连的点拉近一点，避免连线穿过圆心
    for _ in range(24):
        for edge in edges:
            a = positions.get(edge.from_node)
            b = positions.get(edge.to_node)
            if not a or not b:
                continue
            dx, dy = b[0] - a[0], b[1] - a[1]
            distance = math.hypot(dx, dy) or 1.0
            pull = 0.02 * (distance - 90.0)
            ax, ay = a[0] + dx / distance * pull, a[1] + dy / distance * pull
            bx, by = b[0] - dx / distance * pull, b[1] - dy / distance * pull
            positions[edge.from_node] = (min(width - 40, max(40, ax)), min(height - 30, max(30, ay)))
            positions[edge.to_node] = (min(width - 40, max(40, bx)), min(height - 30, max(30, by)))
    return positions


_TOKEN = re.compile(r"[0-9]+(?:\.[0-9]+)?|[A-Za-z]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def search(
    nodes: Sequence[GraphNode],
    query: str,
    *,
    edges: Sequence[GraphEdge] = (),
    limit: int = 8,
) -> list[GraphNode]:
    """按关键词找节点：先按覆盖度排序，同分时把"引用过的"排前面。

    没有向量模型可用时，这是最诚实的做法——它不会假装懂语义，
    但它能把"这句话里出现过这个词"这件事说准。
    """
    query = query.strip()
    if not query:
        return list(nodes)[:limit]
    wanted = _tokens(query)
    if not wanted:
        return []

    scored: list[tuple[float, int, GraphNode]] = []
    for node in nodes:
        hit = wanted & _tokens(node.text)
        if not hit:
            continue
        score = len(hit) / len(wanted)
        scored.append((score, node.hit_count, node))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2].id))
    return [node for _, _, node in scored[:limit]]


def neighbours(node_id: str, edges: Sequence[GraphEdge]) -> list[tuple[str, GraphEdge]]:
    out: list[tuple[str, GraphEdge]] = []
    for edge in edges:
        if edge.from_node == node_id:
            out.append((edge.to_node, edge))
        elif edge.to_node == node_id:
            out.append((edge.from_node, edge))
    return out


def to_rows(nodes: Sequence[dict[str, Any]], edges: Sequence[dict[str, Any]]) -> tuple[list[dict], list[dict]]:
    """仓储层存的是 dict（SQLite 行）；这里把 dataclass 列表转成可写入的形状。"""
    node_rows = [
        {
            "id": node.id,
            "claim_id": node.claim_id,
            "source_id": node.source_id,
            "text": node.text,
            "kind": node.kind,
            "hit_count": node.hit_count,
        }
        for node in nodes
    ]
    edge_rows = [
        {
            "id": edge.id,
            "from_node": edge.from_node,
            "to_node": edge.to_node,
            "relation": edge.relation,
            "weight": edge.weight,
            "origin": edge.origin,
            "note": edge.note,
        }
        for edge in edges
    ]
    return node_rows, edge_rows


def from_rows(
    node_rows: Sequence[dict[str, Any]], edge_rows: Sequence[dict[str, Any]]
) -> tuple[list[GraphNode], list[GraphEdge]]:
    nodes = [
        GraphNode(
            id=row["id"],
            claim_id=row.get("claim_id") or "",
            source_id=row.get("source_id") or "",
            text=row["text"],
            kind=row.get("kind") or "factual",
            hit_count=int(row.get("hit_count") or 0),
        )
        for row in node_rows
    ]
    edges = [
        GraphEdge(
            id=row["id"],
            from_node=row["from_node"],
            to_node=row["to_node"],
            relation=row["relation"],
            weight=float(row["weight"]),
            origin=row["origin"],
            note=row.get("note") or "",
        )
        for row in edge_rows
    ]
    return nodes, edges

# ── 让模型给「已确认说法」找连接 ────────────────────────────────────────
MODULE_LINKS = "graph_links"


@dataclass(frozen=True)
class LinkResult:
    edges: list[GraphEdge]
    attempts: int
    elapsed_ms: int
    note: str = ""


def suggest_links(
    *,
    project,
    nodes: Sequence[GraphNode],
    llm,
    limit: int = MAX_LINK_PAIRS,
) -> LinkResult:
    """把已确认的节点交给模型，让它说有哪几条彼此相关。

    节点是**人确认过的**文本，模型只回答"第 i 条和第 j 条是什么关系"，
    所以这里不做任何文本改写检查——它根本没有改写的权限。
    """
    if len(nodes) < 2:
        raise GraphError("至少要有两条已人工确认的说法，才谈得上连接。")

    lines = []
    for index, node in enumerate(nodes, 1):
        origin = node.source_id or "未挂来源"
        lines.append(f"{index}. {node.text}｜{origin}")
    block = "\n".join(lines)

    try:
        run = llm.generate_json(
            MODULE_LINKS,
            out_model=GraphLinksOut,
            project=project,
            sources=(),
            idempotency_key=f"graph-links-{uuid4().hex[:12]}",
            extra={"nodes_block": block},
        )
    except ServiceError as exc:
        raise GraphError(f"模型没能给出连接（{exc}），可以再点一次。") from exc

    payload = run.data
    pairs = [item.model_dump() for item in payload.links]  # type: ignore[attr-defined]
    edges = model_edges(nodes, pairs, limit=limit)
    note = "" if edges else "模型认为这些说法之间没有值得标出的连接。"
    return LinkResult(edges=edges, attempts=len(run.attempts), elapsed_ms=run.elapsed_ms, note=note)
