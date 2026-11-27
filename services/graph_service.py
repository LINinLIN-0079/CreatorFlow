"""信息图谱：把人确认过的东西连成一张网。

三条硬规则：

1. **只收人采纳的**。待审和被驳回的不进图——图谱是"可以拿去用"的清单，
   不是"模型说过的话"的清单。
2. **整建，不增量**。每次点"更新图谱"都从审核结果重新算一遍（清空再写），
   这样同一批审核结果永远得到同一张图；不会因为点了两次而重复计数。
3. **跨消息合并同名实体**。同一个人/机构在三条消息里出现，图上只有一个节点，
   节点上记着它出现在哪几条消息里——这才是"图谱"相对"列表"的价值。

节点/边的 id 由内容哈希派生（`nd_<sha1(key)[:16]>`），所以重建后 id 不变，
界面上的选中、外部引用都不会因为刷新而失效。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from core.enums import ENTITY_LABEL, RELATION_LABEL, EntityType, RelationType, ReviewStatus
from core.ids import utcnow
from core.schemas import CandidateEntity, CandidateRelation, GraphEdge, GraphNode
from core.validation import merge_key
from services.errors import ServiceError
from storage.repository import Repository


@dataclass(frozen=True)
class BuildResult:
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    merged: int
    messages: int

    @property
    def node_count(self) -> int:
        return len(self.nodes)

    @property
    def edge_count(self) -> int:
        return len(self.edges)


@dataclass(frozen=True)
class GraphView:
    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]

    @property
    def empty(self) -> bool:
        return not self.nodes


def _node_id(key: str) -> str:
    return f"nd_{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}"


def _edge_id(left: str, right: str, rtype: RelationType) -> str:
    raw = f"{min(left, right)}|{max(left, right)}|{rtype.value}"
    return f"eg_{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"


def _fold_alias_groups(groups: dict[str, list[CandidateEntity]]) -> dict[str, str]:
    """同名之外再折一层别名：A 组的别名里有 B 的名字，就把 B 并进 A。

    只做一次闭包（最多 3 轮），不做模糊匹配——把两个不同的东西并成一个，
    比留下两个重复节点更难发现，也更难改回来。
    """
    alias_to_key: dict[str, str] = {}
    for key, members in groups.items():
        for member in members:
            alias_to_key.setdefault(merge_key(member.name), key)
            for alias in member.aliases:
                alias_to_key.setdefault(merge_key(alias), key)

    mapping: dict[str, str] = {}
    for key, members in groups.items():
        target = key
        for _ in range(3):
            candidates = {alias_to_key.get(merge_key(alias), target) for alias in _all_names(members)}
            candidates.add(target)
            # 取"代表成员最多"的那个组名，避免小组合并大组时把大组改名。
            target = max(candidates, key=lambda item: (len(groups.get(item, [])), -len(item)))
            if target == key:
                break
        mapping[key] = target
    return mapping


def _all_names(members: Iterable[CandidateEntity]) -> list[str]:
    names: list[str] = []
    for member in members:
        names.append(member.name)
        names.extend(member.aliases)
    return names


def _build_nodes(groups: dict[str, list[CandidateEntity]]) -> list[GraphNode]:
    now = utcnow()
    nodes: list[GraphNode] = []
    for key, members in groups.items():
        primary = max(members, key=lambda item: (len(item.description), len(item.name)))
        aliases: list[str] = []
        for member in members:
            for name in [member.name, *member.aliases]:
                cleaned = name.strip()
                if cleaned and cleaned != primary.name and cleaned not in aliases:
                    aliases.append(cleaned)
        message_ids: list[str] = []
        for member in members:
            if member.message_id not in message_ids:
                message_ids.append(member.message_id)
        # 类型取"多数票"，平票时取 person > organization > ... 之外的稳定顺序
        votes: dict[EntityType, int] = defaultdict(int)
        for member in members:
            votes[member.etype] += 1
        etype = max(votes.items(), key=lambda item: (item[1], item[0].value))[0]
        description = max((member.description for member in members), key=len, default="")
        nodes.append(
            GraphNode(
                id=_node_id(key),
                key=key,
                name=primary.name,
                etype=etype,
                description=description,
                aliases=aliases[:8],
                message_ids=message_ids,
                mention_count=max(1, len(members)),
                created_at=now,
                updated_at=now,
            )
        )
    nodes.sort(key=lambda node: (-node.mention_count, ENTITY_LABEL[node.etype], node.name))
    return nodes


def _build_edges(
    relations: Sequence[CandidateRelation],
    entity_to_key: dict[str, str],
    key_to_node: dict[str, GraphNode],
) -> list[GraphEdge]:
    now = utcnow()
    buckets: dict[tuple[str, str, RelationType], list[CandidateRelation]] = defaultdict(list)
    for relation in relations:
        left = entity_to_key.get(relation.from_id)
        right = entity_to_key.get(relation.to_id)
        if not left or not right or left == right:
            continue
        buckets[(left, right, relation.rtype)].append(relation)

    edges: list[GraphEdge] = []
    for (left, right, rtype), items in buckets.items():
        from_node = key_to_node[left]
        to_node = key_to_node[right]
        description = max((item.description for item in items), key=len, default="")
        weight = sum(item.confidence for item in items) / len(items)
        edges.append(
            GraphEdge(
                id=_edge_id(from_node.id, to_node.id, rtype),
                from_node=from_node.id,
                to_node=to_node.id,
                rtype=rtype,
                description=description,
                weight=round(min(1.0, max(0.0, weight)), 3),
                support=len(items),
                created_at=now,
            )
        )
    edges.sort(key=lambda edge: (-edge.support, edge.id))
    return edges


def rebuild(repo: Repository) -> BuildResult:
    """从"已采纳"的候选重建整张图。幂等：同样的审核结果 → 同样的图。"""
    entities = repo.approved_entities()
    relations = repo.approved_relations()
    if not entities:
        raise ServiceError("还没有已采纳的实体。先去 ② 人工审核页，把要进图谱的条目确认一遍。")

    groups: dict[str, list[CandidateEntity]] = defaultdict(list)
    for entity in entities:
        groups[merge_key(entity.name)].append(entity)

    mapping = _fold_alias_groups(groups)
    merged_groups: dict[str, list[CandidateEntity]] = defaultdict(list)
    for key, members in groups.items():
        merged_groups[mapping[key]].extend(members)

    nodes = _build_nodes(merged_groups)
    key_to_node = {node.key: node for node in nodes}
    entity_to_key = {entity.id: mapping[merge_key(entity.name)] for entity in entities}
    edges = _build_edges(relations, entity_to_key, key_to_node)

    repo.clear_graph()
    for node in nodes:
        repo.add_node(node)
    for edge in edges:
        repo.add_edge(edge)

    message_ids = {entity.message_id for entity in entities}
    return BuildResult(
        nodes=tuple(nodes),
        edges=tuple(edges),
        merged=len(entities) - len(nodes),
        messages=len(message_ids),
    )


def load(repo: Repository) -> GraphView:
    return GraphView(nodes=tuple(repo.list_nodes()), edges=tuple(repo.list_edges()))


def stats(repo: Repository) -> dict[str, int]:
    """图谱的四个读数。`messages` 是**图里真正用到**的来源条数，不是库里的消息总数——
    这两个数在"部分消息还没审核"时必然不同，混用会让人以为漏导了。"""
    nodes, edges = repo.graph_counts()
    used = {message_id for node in repo.list_nodes() for message_id in node.message_ids}
    approved = repo.review_counts()["entity_approved"]
    return {"nodes": nodes, "edges": edges, "messages": len(used), "approved": approved}


# ── 布局：按类型分簇，纯 Python，确定性（同输入同图）───────────────────
def layout(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    width: float = 960.0,
    height: float = 620.0,
    *,
    cluster: str = "type",
) -> dict[str, tuple[float, float]]:
    """分簇排布：同一簇的东西围成一圈，簇与簇摊开在画布上。

    两种口径（设置页可切）：
    - `type`（默认）：按实体类型分簇——一眼看出"这批信息里人/机构/地点各占多少"；
    - `message`：按来源消息分簇——一眼看出"哪条消息贡献了哪一块"。

    为什么不用力导向：实体一多（30 个以上）边就把所有点吸到中心糊成一团，
    而"分成几块、各有多少"恰恰是这张图最该一眼看出来的结构。
    """
    count = len(nodes)
    if count == 0:
        return {}
    if count == 1:
        return {nodes[0].id: (width / 2, height / 2)}

    groups: dict[str, list[GraphNode]] = {}
    if cluster == "message":
        for node in nodes:
            key = node.message_ids[0] if node.message_ids else "未记录来源"
            groups.setdefault(key, []).append(node)
        keys = sorted(groups, key=lambda item: (-len(groups[item]), item))
    else:
        for node in nodes:
            groups.setdefault(ENTITY_LABEL[node.etype], []).append(node)
        keys = sorted(groups, key=lambda item: (-len(groups[item]), item))
    cols = 2 if len(keys) <= 2 else 3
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
        ring = min(cell_w, cell_h) * 0.30 + 5.0 * min(len(members), 12)
        for order, node in enumerate(members):
            angle = (2 * math.pi * order / len(members)) - math.pi / 2
            positions[node.id] = (cx + ring * math.cos(angle), cy + ring * math.sin(angle))

    # 轻微松弛：把有边的点拉近一点，避免长线穿过整个画布
    for _ in range(8):
        for edge in edges:
            a = positions.get(edge.from_node)
            b = positions.get(edge.to_node)
            if not a or not b:
                continue
            dx, dy = b[0] - a[0], b[1] - a[1]
            distance = math.hypot(dx, dy) or 1.0
            pull = 0.005 * (distance - 170.0)
            ax, ay = a[0] + dx / distance * pull, a[1] + dy / distance * pull
            bx, by = b[0] - dx / distance * pull, b[1] - dy / distance * pull
            positions[edge.from_node] = (min(width - 60, max(60, ax)), min(height - 50, max(50, ay)))
            positions[edge.to_node] = (min(width - 60, max(60, bx)), min(height - 50, max(50, by)))
    return positions


# ── 查询 ────────────────────────────────────────────────────────────────
_TOKEN = re.compile(r"[0-9]+(?:\.[0-9]+)?|[A-Za-z]+|[\u4e00-\u9fff]")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def search(nodes: Sequence[GraphNode], query: str, *, limit: int = 12) -> list[GraphNode]:
    """按关键词找节点：先按覆盖度排序，同分时把提及次数多的排前面。

    没有向量模型可用时，这是最诚实的做法——它不会假装懂语义，
    但它能把"这个名字里出现过这些字"这件事说准。
    """
    query = query.strip()
    if not query:
        return list(nodes)[:limit]
    wanted = _tokens(query)
    if not wanted:
        return []

    scored: list[tuple[float, int, GraphNode]] = []
    for node in nodes:
        haystack = " ".join([node.name, *node.aliases, node.description])
        hit = wanted & _tokens(haystack)
        if not hit:
            continue
        score = len(hit) / len(wanted)
        if wanted <= _tokens(node.name):
            score += 0.5  # 名字直接命中优先于只命中说明
        scored.append((score, node.mention_count, node))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2].name))
    return [node for _, _, node in scored[:limit]]


def neighbours(
    node_id: str, edges: Sequence[GraphEdge]
) -> list[tuple[str, GraphEdge, str]]:
    """返回 (邻居节点 id, 边, 方向)。方向 "out" / "in"，界面上箭头要分得清。"""
    out: list[tuple[str, GraphEdge, str]] = []
    for edge in edges:
        if edge.from_node == node_id:
            out.append((edge.to_node, edge, "out"))
        elif edge.to_node == node_id:
            out.append((edge.from_node, edge, "in"))
    return out


def edge_label(edge: GraphEdge) -> str:
    return RELATION_LABEL.get(edge.rtype, edge.rtype.value)


def node_evidence(repo: Repository, node: GraphNode) -> list[dict[str, str]]:
    """这个节点在哪些消息里、以什么原话被提到（只取已采纳的候选）。"""
    from core.validation import merge_key as key_of

    names = {node.key, *(key_of(alias) for alias in node.aliases)}
    messages = {message.id: message for message in repo.list_messages()}
    rows: list[dict[str, str]] = []
    for entity in repo.approved_entities():
        if key_of(entity.name) not in names:
            continue
        message = messages.get(entity.message_id)
        rows.append(
            {
                "message": message.title if message else "（消息已删除）",
                "name": entity.name,
                "evidence": entity.evidence or "（模型未给引文）",
                "description": entity.description,
                "edited": "是" if entity.edited else "",
            }
        )
    return rows


def remove_node(repo: Repository, node_id: str) -> None:
    node = repo.get_node(node_id)
    if node is None:
        raise ServiceError("这个节点已经不在图里了，刷新看看。")
    repo.delete_node(node_id)


def remove_edge(repo: Repository, edge_id: str) -> None:
    repo.delete_edge(edge_id)


def moment() -> str:
    return _fmt(utcnow())


def _fmt(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")
