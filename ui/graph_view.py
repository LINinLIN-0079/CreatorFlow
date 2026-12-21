"""图谱页的取数层：把当前模型（实体 + 关系）算成画布要的入参。

画布本体在 `ui/graph_motion.py`（旧版的 2D 力导向 + 3D 星图双读法）。
这里只做三件事：分簇排布（`graph_service.layout`）、取来源标题（给簇起名字）、
把当页偏好翻成参数。视图层不该知道 `GraphNode` 长什么样，画布也不该知道仓储怎么查。
"""

from __future__ import annotations

from collections.abc import Sequence

from core.schemas import GraphEdge, GraphNode, NodeProfile
from services import graph_service as gs
from ui import graph_motion


def source_titles(repo, nodes: Sequence[GraphNode]) -> dict[str, str]:
    """簇名要用的消息标题：id → title。

    只查图上真正引用到的消息（`message_ids` 去重），免得为了几个簇名把整张消息表读一遍。
    """
    wanted: set[str] = set()
    for node in nodes:
        wanted.update(node.message_ids)
    if not wanted:
        return {}
    return {
        message.id: message.title
        for message in repo.list_messages(limit=len(wanted) + 20)
        if message.id in wanted
    }


def render(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    *,
    repo,
    cluster: str = "type",
    label_mode: str = "name",
    matched: set[str] | None = None,
    selected: str | None = None,
    profiles: Sequence[NodeProfile] | None = None,
) -> dict[str, tuple[float, float]]:
    """排布 + 画布。返回坐标，调用方如果还要画别的东西可以复用。"""
    positions = gs.layout(nodes, edges, cluster=cluster)
    extras = {
        profile.node_key: profile.extras
        for profile in (profiles if profiles is not None else repo.list_profiles())
        if profile.extras
    }
    graph_motion.render(
        nodes,
        edges,
        positions,
        cluster=cluster,
        selected=selected,
        matched=matched or set(),
        all_edges=edges,
        titles=source_titles(repo, nodes),
        label_mode=label_mode,
        extras=extras,
    )
    return positions
