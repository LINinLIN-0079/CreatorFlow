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

from core.enums import (
    ENTITY_LABEL,
    RELATION_LABEL,
    ActorType,
    EntityType,
    EventAction,
    RelationType,
    ReviewStatus,
    TargetType,
    is_graph_type,
)
from core.ids import new_id, utcnow
from core.schemas import (
    CandidateEntity,
    CandidateRelation,
    GraphEdge,
    GraphNode,
    GraphVersion,
    NodeProfile,
    ReviewEvent,
)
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


@dataclass(frozen=True)
class Preview:
    """还没落库的一张图：给"预览更新"用，和 rebuild 走同一套算法。"""

    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    used: int      # 真正进图（类型属于六类之一）的候选实体条数
    messages: int


@dataclass(frozen=True)
class NodeChange:
    kind: str          # new / updated / removed
    node: GraphNode
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class EdgeChange:
    kind: str          # new / updated / removed
    edge: GraphEdge
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class GraphDiff:
    """当前图与"按最新审核结果重算"的差。只描述差，不动库。"""

    nodes: tuple[NodeChange, ...] = ()
    edges: tuple[EdgeChange, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.nodes and not self.edges

    def node_counts(self) -> dict[str, int]:
        return _count(self.nodes)

    def edge_counts(self) -> dict[str, int]:
        return _count(self.edges)


def _count(changes: Sequence[NodeChange] | Sequence[EdgeChange]) -> dict[str, int]:
    counts = {"new": 0, "updated": 0, "removed": 0}
    for change in changes:
        counts[change.kind] = counts.get(change.kind, 0) + 1
    return counts


def _node_id(key: str) -> str:
    return f"nd_{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}"


def _edge_id(left: str, right: str, rtype: RelationType) -> str:
    # 方向必须参与 id：schema 中 UNIQUE(from_node, to_node, rtype) 是有向的，
    # 若用 min/max 抹平方向，A→B 与 B→A 两条合法边会撞主键，rebuild() 直接崩。
    raw = f"{left}|{right}|{rtype.value}"
    return f"eg_{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]}"


def _fold_alias_groups(groups: dict[str, list[CandidateEntity]]) -> dict[str, str]:
    """同名之外再折一层别名：A 组的别名里有 B 的名字，就把 B 并进 A。

    别名能连成链，也能成环（A 的别名是 B、B 的别名是 A，甚至 A→B→C→A）。
    所以这里不做"迭代 N 轮就收工"——那样环上的组会按轮次算出不同的目标，
    同一个实体会在两次 rebuild 之间换节点。改成并查集：能连上的组并成连通块，
    每块只选一个代表，必然收敛，结果与遍历顺序无关。

    只认别名，不做模糊匹配——把两个不同的东西并成一个，比留下两个重复节点更难发现。
    """
    alias_to_keys: dict[str, set[str]] = {}
    for key, members in groups.items():
        for name in {merge_key(item) for item in _all_names(members)}:
            if name:
                alias_to_keys.setdefault(name, set()).add(key)

    parent: dict[str, str] = {key: key for key in groups}

    def find(key: str) -> str:
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != root:  # 路径压缩
            parent[key], key = root, parent[key]
        return root

    for keys in alias_to_keys.values():
        if len(keys) < 2:
            continue
        ordered = sorted(keys)
        base = find(ordered[0])
        for other in ordered[1:]:
            root = find(other)
            if root != base:
                parent[root] = base

    components: dict[str, list[str]] = {}
    for key in groups:
        components.setdefault(find(key), []).append(key)

    mapping: dict[str, str] = {}
    for keys in components.values():
        # 代表取代表成员最多的组；一样多时取字典序最小的，保证两次重建结果一致。
        target = min(keys, key=lambda item: (-len(groups[item]), item))
        for key in keys:
            mapping[key] = target
    return mapping


def _all_names(members: Iterable[CandidateEntity]) -> list[str]:
    names: list[str] = []
    for member in members:
        names.append(member.name)
        names.extend(member.aliases)
    return names


def _build_nodes(groups: dict[str, list[CandidateEntity]]) -> tuple[list[GraphNode], int]:
    """把候选实体合成节点。返回 (节点列表, 真正进图的实体条数)。

    时间 / 数量 / 其他 是**属性**：它们可以出现在候选里（那是抽取的原始结果），
    但不单独成点——一张图只要点太多，就没人愿意看了。一个名字下如果既有
    "组织"也有"时间"，按该名字下**属于六类的那些**成员的多数票定类型；
    全组都是属性时整组跳过。
    """
    now = utcnow()
    nodes: list[GraphNode] = []
    used = 0
    for key, members in groups.items():
        graph_members = [member for member in members if is_graph_type(member.etype)]
        if not graph_members:
            continue
        used += len(graph_members)
        primary = max(graph_members, key=lambda item: (len(item.description), len(item.name)))
        aliases: list[str] = []
        for member in graph_members:
            for name in [member.name, *member.aliases]:
                cleaned = name.strip()
                if cleaned and cleaned != primary.name and cleaned not in aliases:
                    aliases.append(cleaned)
        message_ids: list[str] = []
        for member in graph_members:
            if member.message_id not in message_ids:
                message_ids.append(member.message_id)
        # 类型取"多数票"，平票时按枚举值的稳定顺序
        votes: dict[EntityType, int] = defaultdict(int)
        for member in graph_members:
            votes[member.etype] += 1
        etype = max(votes.items(), key=lambda item: (item[1], item[0].value))[0]
        description = max((member.description for member in graph_members), key=len, default="")
        nodes.append(
            GraphNode(
                id=_node_id(key),
                key=key,
                name=primary.name,
                etype=etype,
                description=description,
                aliases=aliases[:8],
                message_ids=message_ids,
                mention_count=max(1, len(graph_members)),
                created_at=now,
                updated_at=now,
            )
        )
    nodes.sort(key=lambda node: (-node.mention_count, ENTITY_LABEL[node.etype], node.name))
    return nodes, used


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


def preview(repo: Repository) -> Preview:
    """按当前审核结果算一张图，但不写库。"""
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

    nodes, used = _build_nodes(merged_groups)
    if not nodes:
        raise ServiceError(
            "已采纳的条目里没有能单独成点的东西：时间、数量、其他属于属性。"
            "回审核页再确认一些人物 / 组织 / 地点这类条目。"
        )
    nodes = _apply_profiles(nodes, repo.list_profiles())

    key_to_node = {node.key: node for node in nodes}
    entity_to_key: dict[str, str] = {}
    for entity in entities:
        key = mapping[merge_key(entity.name)]
        if key in key_to_node:
            entity_to_key[entity.id] = key
    edges = _build_edges(relations, entity_to_key, key_to_node)

    message_ids = {entity.message_id for entity in entities if entity.id in entity_to_key}
    return Preview(
        nodes=tuple(nodes),
        edges=tuple(edges),
        used=used,
        messages=len(message_ids),
    )


def _apply_profiles(nodes: Sequence[GraphNode], profiles: Sequence[NodeProfile]) -> list[GraphNode]:
    """把用户手改的档案盖在自动结果上。

    只盖填过的字段：档案里空着的项继续跟着模型走，这样"改一次名字"不会把
    模型的描述、别名、提及次数一起冻住。
    """
    by_key = {profile.node_key: profile for profile in profiles}
    merged: list[GraphNode] = []
    for node in nodes:
        profile = by_key.get(node.key)
        if profile is None:
            merged.append(node)
            continue
        merged.append(
            node.model_copy(
                update={
                    "name": profile.name or node.name,
                    "etype": profile.etype or node.etype,
                    "description": profile.description or node.description,
                    "aliases": node.aliases if profile.aliases is None else profile.aliases,
                    "updated_at": profile.updated_at,
                }
            )
        )
    return merged


def rebuild(repo: Repository) -> BuildResult:
    """从"已采纳"的候选重建整张图。幂等：同样的审核结果 → 同样的图。"""
    plan = preview(repo)
    repo.replace_graph(plan.nodes, plan.edges)
    return BuildResult(
        nodes=plan.nodes,
        edges=plan.edges,
        merged=plan.used - len(plan.nodes),
        messages=plan.messages,
    )


def build_selected(repo: Repository, keys: Iterable[str]) -> BuildResult:
    """只把勾中的实体写进图：新增/更新这些点，端点缺一个的边跳过，别的点不动。

    和 rebuild 的区别就在最后一句：rebuild 是"这张图应该长这样"，会把没勾的
    一起推平；build_selected 是"把这几个补进去"，图上原有的东西一律保留。
    """
    wanted = {key for key in keys}
    if not wanted:
        raise ServiceError("没有勾选任何实体。勾几个再生成，或者直接全选。")
    plan = preview(repo)
    nodes = tuple(node for node in plan.nodes if node.key in wanted)
    if not nodes:
        raise ServiceError("勾选的条目都没法单独成点（时间、数量属于属性）。换个类别再试。")
    kept = {node.id for node in nodes}
    edges = tuple(
        edge for edge in plan.edges if edge.from_node in kept and edge.to_node in kept
    )
    repo.upsert_graph(nodes, edges)
    messages = {message_id for node in nodes for message_id in node.message_ids}
    return BuildResult(
        nodes=nodes,
        edges=edges,
        merged=0,
        messages=len(messages),
    )


def rebuild_selected(repo: Repository, keys: Iterable[str]) -> BuildResult:
    """按勾选重建这张图：勾中的是图上全部节点，没勾的从图上消失。

    和 build_selected 的区别：那个是"补几个进去"，这个是"这张图就长这样"。
    人工档案按 node_key 存，不在 graph_node 里，所以删节点不会丢档案——
    下回把同一个 key 勾回来，改名与说明还在。
    """
    wanted = {key for key in keys}
    if not wanted:
        raise ServiceError("没有勾选任何实体。想清空图请用「清空图谱」。")
    plan = preview(repo)
    nodes = tuple(node for node in plan.nodes if node.key in wanted)
    if not nodes:
        raise ServiceError("勾选的条目都没法单独成点（时间、数量属于属性）。换个类别再试。")
    kept = {node.id for node in nodes}
    edges = tuple(
        edge for edge in plan.edges if edge.from_node in kept and edge.to_node in kept
    )
    repo.replace_graph(nodes, edges)
    messages = {message_id for node in nodes for message_id in node.message_ids}
    return BuildResult(
        nodes=nodes,
        edges=edges,
        merged=0,
        messages=len(messages),
    )


# ── 差异：重算结果 vs 现在这张图 ─────────────────────────────────────────
_NODE_FIELDS = ("name", "etype", "description", "aliases", "mention_count", "message_ids")
_EDGE_FIELDS = ("description", "weight", "support")


def _edge_identity(edge: GraphEdge, key_of: dict[str, str]) -> tuple[str, str, str]:
    """边的身份用"两端节点的 key + 关系类型"，不用 id。

    节点 id 由 key 哈希得来、重建后不变；但万一两端里有一个换了 key，
    按 id 比会同时报"删一条、加一条"，按 key 比才看得出只是端点变了。
    """
    return (
        key_of.get(edge.from_node, edge.from_node),
        key_of.get(edge.to_node, edge.to_node),
        edge.rtype.value,
    )


def diff(
    current: GraphView,
    plan: Preview,
) -> GraphDiff:
    current_by_key = {node.key: node for node in current.nodes}
    plan_by_key = {node.key: node for node in plan.nodes}

    node_changes: list[NodeChange] = []
    for key, node in plan_by_key.items():
        old = current_by_key.get(key)
        if old is None:
            node_changes.append(NodeChange(kind="new", node=node))
            continue
        fields = tuple(
            field for field in _NODE_FIELDS if getattr(old, field) != getattr(node, field)
        )
        if fields:
            node_changes.append(NodeChange(kind="updated", node=node, fields=fields))
    for key, node in current_by_key.items():
        if key not in plan_by_key:
            node_changes.append(NodeChange(kind="removed", node=node))

    ids_current = {node.id: node.key for node in current.nodes}
    ids_plan = {node.id: node.key for node in plan.nodes}
    current_edges = {_edge_identity(edge, ids_current): edge for edge in current.edges}
    plan_edges = {_edge_identity(edge, ids_plan): edge for edge in plan.edges}

    edge_changes: list[EdgeChange] = []
    for identity, edge in plan_edges.items():
        old = current_edges.get(identity)
        if old is None:
            edge_changes.append(EdgeChange(kind="new", edge=edge))
            continue
        fields = tuple(
            field for field in _EDGE_FIELDS if getattr(old, field) != getattr(edge, field)
        )
        if fields:
            edge_changes.append(EdgeChange(kind="updated", edge=edge, fields=fields))
    for identity, edge in current_edges.items():
        if identity not in plan_edges:
            edge_changes.append(EdgeChange(kind="removed", edge=edge))

    return GraphDiff(nodes=tuple(node_changes), edges=tuple(edge_changes))


def apply_diff(
    repo: Repository,
    changes: GraphDiff,
    *,
    node_ids: set[str] | None = None,
    edge_ids: set[str] | None = None,
) -> dict[str, int]:
    """只写勾选的那些变更。没勾的保持原样——这是"可挑选更新"的全部意思。"""
    applied = {"nodes": 0, "edges": 0, "skipped": 0}
    for change in changes.nodes:
        if node_ids is not None and change.node.id not in node_ids:
            continue
        if change.kind == "removed":
            repo.delete_node(change.node.id)
        else:
            repo.upsert_node(change.node)
        applied["nodes"] += 1

    for change in changes.edges:
        if edge_ids is not None and change.edge.id not in edge_ids:
            continue
        if change.kind == "removed":
            repo.delete_edge(change.edge.id)
            applied["edges"] += 1
            continue
        # 两端有一端没在图里（比如那端的节点被取消勾选没写进来），这条边先跳过
        if repo.get_node(change.edge.from_node) is None or repo.get_node(change.edge.to_node) is None:
            applied["skipped"] += 1
            continue
        repo.upsert_edge(change.edge)
        applied["edges"] += 1
    return applied


# ── 节点档案（用户手改）──────────────────────────────────────────────────
def save_profile(
    repo: Repository,
    *,
    node_key: str,
    name: str = "",
    etype: EntityType | None = None,
    description: str = "",
    aliases: list[str] | None = None,
    extras: dict[str, str] | None = None,
) -> NodeProfile:
    """存一份覆盖项，并立刻同步到图上的那个节点（不用等下次重建）。"""
    node = repo.find_node(node_key)
    if node is None:
        raise ServiceError("图上找不到这个节点，刷新看看。")
    profile = NodeProfile(
        node_key=node_key,
        name=name.strip()[:60],
        etype=etype,
        description=description.strip()[:300],
        aliases=None if aliases is None else [item.strip() for item in aliases if item.strip()][:8],
        extras={str(k).strip()[:24]: str(v).strip()[:80] for k, v in (extras or {}).items() if str(k).strip()},
        updated_at=utcnow(),
    )
    if profile.is_empty:
        repo.delete_profile(node_key)
    else:
        repo.save_profile(profile)
    effective = _apply_profiles([node], [profile] if not profile.is_empty else [])[0]
    repo.upsert_node(effective.model_copy(update={"updated_at": utcnow()}))
    _log(repo, TargetType.node, node.id, f"改节点档案「{effective.name}」", action=EventAction.edited)
    return profile


def clear_profile(repo: Repository, node_key: str) -> None:
    node = repo.find_node(node_key)
    repo.delete_profile(node_key)
    if node is not None:
        _log(repo, TargetType.node, node.id, f"清掉节点「{node.name}」的手改档案")


# ── 版本快照 ────────────────────────────────────────────────────────────
def snapshot(repo: Repository, label: str, note: str = "") -> GraphVersion:
    nodes = repo.list_nodes()
    edges = repo.list_edges()
    version = repo.add_version(label, note, nodes, edges)
    _log(repo, TargetType.node, version.id, f"存了一个版本「{version.label}」")
    return version


def restore(repo: Repository, version_id: str) -> tuple[int, int]:
    """把某个版本写回当前图（先不管当前内容，调用方负责先快照）。"""
    loaded = repo.load_version(version_id)
    if loaded is None:
        raise ServiceError("这个版本已经不存在了。")
    version, nodes, edges = loaded
    repo.replace_graph(nodes, edges)
    _log(repo, TargetType.node, version.id, f"恢复到版本「{version.label}」")
    return len(nodes), len(edges)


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


def _log(
    repo: Repository,
    target_type: TargetType,
    target_id: str,
    note: str,
    *,
    action: EventAction = EventAction.reset,
) -> None:
    """图上的手动删改也进事件流——否则"图里少了三个节点"事后无从解释。"""
    repo.add_event(
        ReviewEvent(
            id=new_id("review"),
            target_type=target_type,
            target_id=target_id,
            action=action,
            before_status=None,
            after_status=None,
            before_text=None,
            after_text=None,
            actor_type=ActorType.human,
            actor_label="local_user",
            note=note[:300],
            created_at=utcnow(),
        )
    )


def clear(repo: Repository) -> int:
    """清空图谱（保留审核结果），并记一条事件。返回清掉的节点数。"""
    nodes, _edges = repo.graph_counts()
    repo.clear_graph()
    _log(repo, TargetType.node, "*", f"清空图谱，删掉 {nodes} 个节点")
    return nodes


def remove_node(repo: Repository, node_id: str) -> None:
    node = repo.get_node(node_id)
    if node is None:
        raise ServiceError("这个节点已经不在图里了，刷新看看。")
    repo.delete_node(node_id)
    _log(repo, TargetType.node, node_id, f"从图谱删除节点「{node.name}」")


def remove_edge(repo: Repository, edge_id: str) -> None:
    repo.delete_edge(edge_id)
    _log(repo, TargetType.edge, edge_id, "从图谱删除一条关系")


def moment() -> str:
    return _fmt(utcnow())


def _fmt(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")
