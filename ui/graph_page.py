"""③ 信息图谱：把"已采纳"的条目连成一张网。

这一页的核心判断：**图是审核结果的视图，不是另一个数据源**。
所以这里没有"手动加节点"——想加东西，回 ② 去采纳；想删，先在图谱里删，
再决定要不要去 ② 改回待审。这样"图上有什么"永远能追溯到"谁采纳了它"。

图谱每次整建（清空再写），因为审核状态随时会变；节点 id 由内容哈希派生，
所以重建后 id 不变，选中与外部引用都不会失效。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from config.version import __version__
from core.enums import ENTITY_LABEL, RELATION_LABEL, EntityType
from services import graph_service, preferences, review_service
from services.errors import ServiceError
from ui import common, components, graph_view, runtime


def _readout(repo) -> list[tuple[str, str]]:
    stats = graph_service.stats(repo)
    summary = review_service.summarize(repo)
    return [
        ("节点", str(stats["nodes"])),
        ("关系", str(stats["edges"])),
        ("来源消息", str(stats["messages"])),
        ("可入库", str(summary.entity_approved)),
    ]


def _rebuild(repo) -> None:
    try:
        result = graph_service.rebuild(repo)
    except ServiceError as exc:
        st.error(exc.message_zh)
        return
    # 先存 flash 再 rerun：直接 st.success 会被紧跟着的重跑冲掉（实测踩过两次了）。
    st.session_state["cf_graph_flash"] = (
        f"图谱已更新：{result.node_count} 个节点、{result.edge_count} 条关系"
        + (f"（合并了 {result.merged} 条同名条目）" if result.merged else "")
    )
    st.rerun()


def _canvas_block(view, prefs: preferences.Preferences) -> None:
    nodes, edges = list(view.nodes), list(view.edges)
    positions = graph_service.layout(
        nodes, edges, width=960.0, height=560.0, cluster=prefs.graph_cluster
    )

    top = st.columns([3, 2])
    with top[0]:
        st.markdown(graph_view.legend_html(nodes), unsafe_allow_html=True)
    with top[1]:
        query = st.text_input("在图里找", placeholder="输入名字或关键词", label_visibility="collapsed")

    if query.strip():
        matched = graph_service.search(nodes, query, limit=8)
        if matched:
            st.caption("命中：" + "、".join(f"**{node.name}**" for node in matched))
        else:
            st.caption("没有命中。换个词，或者这条信息还没被采纳。")

    graph_view.render(
        nodes,
        edges,
        positions,
        label_mode=prefs.node_label_mode,
        show_edge_labels=prefs.show_edge_labels,
    )


def _detail_block(repo, view) -> None:
    if not view.nodes:
        return
    components.section("02", "节点档案", "点开一条，看它从哪来、连着什么")
    options = {node.id: node for node in view.nodes}
    labels = {
        node.id: f"{node.name}（{ENTITY_LABEL[node.etype]} · 提及 {node.mention_count}）"
        for node in view.nodes
    }
    picked = st.selectbox(
        "选择节点",
        options=list(options),
        format_func=lambda key: labels[key],
        key="cf_node_pick",
    )
    node = options[picked]
    linked = graph_service.neighbours(node.id, view.edges)
    by_id = {item.id: item for item in view.nodes}

    left, right = st.columns([2, 3], gap="large")
    with left:
        st.markdown(f"### {node.name}")
        st.caption(
            f"{ENTITY_LABEL[node.etype]} · 提及 {node.mention_count} 次 · 连接 {len(linked)} 条"
        )
        if node.description:
            st.markdown(node.description)
        if node.aliases:
            st.caption("别名：" + "、".join(node.aliases))
        if st.button("从图谱中删除这个节点", key=f"del_{node.id}"):
            try:
                graph_service.remove_node(repo, node.id)
            except ServiceError as exc:
                st.error(exc.message_zh)
            else:
                st.warning(
                    "已从图谱删除。下次「更新图谱」会按审核结果重新生成——"
                    "想永久去掉，去 ② 驳回它。"
                )
                st.rerun()

    with right:
        if linked:
            components.table(
                ["方向", "关系", "对象", "支持"],
                [
                    [
                        "→" if direction == "out" else "←",
                        RELATION_LABEL[edge.rtype],
                        by_id[other].name if other in by_id else "?",
                        str(edge.support),
                    ]
                    for other, edge, direction in linked
                ],
            )
        else:
            st.caption("这个节点还没有连线。同一句话里出现两个实体时，模型才有机会给出关系。")

        evidence = graph_service.node_evidence(repo, node)
        with st.expander(f"原文依据（{len(evidence)} 条）", expanded=False):
            for row in evidence:
                st.markdown(
                    f"**{row['message']}**　·　写作「{row['name']}」"
                    + ("　·　人工改写" if row["edited"] else "")
                )
                st.markdown(f"> {row['evidence']}")
                if row["description"]:
                    st.caption(row["description"])


def _edges_block(repo, view) -> None:
    if not view.edges:
        return
    components.section("03", "关系清单", "想删哪条，点右侧按钮")
    by_id = {node.id: node for node in view.nodes}
    for edge in view.edges:
        left = by_id.get(edge.from_node)
        right = by_id.get(edge.to_node)
        cols = st.columns([4, 1])
        with cols[0]:
            st.markdown(
                f"**{left.name if left else '?'}** —{RELATION_LABEL[edge.rtype]}→ "
                f"**{right.name if right else '?'}**　"
                f"<span style='color:#8a8271;font-size:11px'>支持 {edge.support} · 把握 {edge.weight:.2f}</span>",
                unsafe_allow_html=True,
            )
            if edge.description:
                st.caption(edge.description)
        with cols[1]:
            if st.button("删除", key=f"de_{edge.id}", use_container_width=True):
                graph_service.remove_edge(repo, edge.id)
                st.rerun()


def render(settings: Settings) -> None:
    repo = runtime.get_repo(settings)
    prefs = preferences.load(settings.db_path.parent)
    components.page_header(
        "信息图谱",
        "只有被人工采纳的实体与关系才在这里。点一个节点，看它连着什么、从哪条消息来。",
        eyebrow="CREATORFLOW · 03 图谱",
        readout=_readout(repo),
        page_key="graph",
    )

    flash = st.session_state.pop("cf_graph_flash", None)
    if flash:
        st.success(flash)
    view = graph_service.load(repo)
    summary = review_service.summarize(repo)

    actions = st.columns([2, 2, 4])
    if actions[0].button("更新图谱", type="primary", use_container_width=True):
        _rebuild(repo)
    if actions[1].button("清空图谱", use_container_width=True, disabled=view.empty):
        repo.clear_graph()
        st.warning("图谱已清空。审核结果没动，点「更新图谱」可以按同样的结果重建。")
        st.rerun()
    actions[2].caption(
        f"已采纳 {summary.entity_approved} 个实体 / {summary.relation_approved} 条关系"
        + (f"；还有 {summary.pending} 条待审" if summary.pending else "")
    )

    if view.empty:
        if summary.entity_approved == 0:
            components.empty("图谱还是空的", "去 ② 采纳几条实体与关系，再回来点「更新图谱」。")
        else:
            components.empty(
                "审核结果还没录进图谱",
                f"已经有 {summary.entity_approved} 个实体被采纳，点上面的「更新图谱」就能看到它们。",
            )
        common.footer(settings, __version__, page="信息图谱")
        return

    components.section("01", "全图", "拖动节点 · 点击查看 · 空处取消")
    _canvas_block(view, prefs)
    _detail_block(repo, view)
    _edges_block(repo, view)

    components.next_step(
        "去 ④ 导出成 Markdown / JSON / Mermaid / HTML", "一份图谱可以同时导出多种格式"
    )
    common.footer(settings, __version__, page="信息图谱")
