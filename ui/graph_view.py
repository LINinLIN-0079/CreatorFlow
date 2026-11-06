"""信息图谱的界面：一张 SVG 图 + 一个能点开看的详情面板。

没有用图数据库或可视化库：点只有几十个，纯 Python 算坐标、直接出 SVG，
省掉依赖，也省掉"浏览器里再跑一遍布局"的不确定性。
"""

from __future__ import annotations

import html
from typing import Sequence

import streamlit as st

from core.enums import ReviewStatus
from services import graph_service as gs
from ui import components as c

SESSION_KEY = "cf_graph_node"
SEARCH_KEY = "cf_graph_query"

_EDGE_STROKE = {
    "same_source": "#8A8375",
    "related": "#6B6459",
    "supports": "#3E6B4A",
    "conflicts": "#9E2B1B",
    "extends": "#5A6B7A",
}


def _fit(
    positions: dict[str, tuple[float, float]], pad: float = 46.0
) -> tuple[float, float, float, float]:
    """把图裁到内容大小：三个点时不要画在 720×460 的大空纸中间。"""
    xs = [p[0] for p in positions.values()] or [0.0]
    ys = [p[1] for p in positions.values()] or [0.0]
    x0, x1 = min(xs) - pad, max(xs) + pad
    y0, y1 = min(ys) - pad, max(ys) + pad
    return x0, y0, max(120.0, x1 - x0), max(110.0, y1 - y0)


def _svg(
    nodes: Sequence[gs.GraphNode],
    edges: Sequence[gs.GraphEdge],
    positions: dict[str, tuple[float, float]],
    *,
    selected: str | None,
    matched: set[str],
) -> str:
    # 宽度固定 720（这样字号的视觉大小稳定），只按内容的纵向范围裁高度，
    # 免得三个点画在一大张空纸中间。
    ys = [p[1] for p in positions.values()] or [230.0]
    span = max(ys) - min(ys)
    h = min(460.0, max(240.0, span + 150))
    y0 = (min(ys) + max(ys)) / 2 - h / 2
    x0, w = 0.0, 720.0
    parts = [
        f'<svg viewBox="0 {y0:.0f} 720 {h:.0f}" width="100%" '
        f'style="max-height:{h:.0f}px;display:block;border:1px solid rgba(23,20,13,.18)" '
        f'xmlns="http://www.w3.org/2000/svg">',
        f'<rect x="{x0:.0f}" y="{y0:.0f}" width="{w:.0f}" height="{h:.0f}" fill="#F1EBDE"/>',
    ]

    for edge in edges:
        a = positions.get(edge.from_node)
        b = positions.get(edge.to_node)
        if not a or not b:
            continue
        touched = selected in (edge.from_node, edge.to_node)
        dash = ' stroke-dasharray="5 4"' if edge.origin == "model" else ""
        parts.append(
            f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
            f'stroke="{_EDGE_STROKE.get(edge.relation, "#6B6459")}" '
            f'stroke-width="{2.4 if touched else 1.3:.1f}" '
            f'stroke-opacity="{0.95 if touched else 0.55:.2f}"{dash}/>'
        )

    for node in nodes:
        x, y = positions[node.id]
        is_sel = node.id == selected
        is_hit = node.id in matched
        fill = "#9E2B1B" if is_sel else ("#17140D" if is_hit else "#4A4237")
        radius = 11 if is_sel else (9 if is_hit else 7.5)
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{fill}" '
            f'stroke="#F1EBDE" stroke-width="1.5"><title>'
            f"{html.escape(node.text)}</title></circle>"
        )
        label = node.text if len(node.text) <= 12 else node.text[:12] + "…"
        parts.append(
            f'<text x="{x:.1f}" y="{y - radius - 9:.1f}" text-anchor="middle" '
            f'font-family="Cascadia Mono, Consolas, monospace" font-size="12" '
            f'fill="{"#9E2B1B" if is_sel else "#4A4237"}">{html.escape(label)}</text>'
        )

    if not edges and len(nodes) > 1:
        parts.append(
            f'<text x="{x0 + w / 2:.0f}" y="{y0 + h - 14:.0f}" text-anchor="middle" '
            f'font-family="Microsoft YaHei, sans-serif" font-size="12" fill="#8A8375">'
            f"暂时没有连线——点上面的「让模型找连接」</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _detail(repo, node: gs.GraphNode, edges: Sequence[gs.GraphEdge], by_id: dict[str, gs.GraphNode]) -> None:
    c.hint(f"来源：{node.source_id or '未挂来源'} · 被查看 {node.hit_count} 次 · 节点 {node.id}")
    st.markdown(f"**{node.text}**")
    claim = repo.get_claim(node.claim_id) if node.claim_id else None
    if claim is not None:
        status = {
            ReviewStatus.human_confirmed: "已人工确认",
            ReviewStatus.rejected: "已驳回",
            ReviewStatus.needs_review: "待核实",
        }.get(claim.review_status, claim.review_status.value)
        c.hint(f"审核状态：{status} · 主张 {claim.id}")
        if claim.evidence_text:
            st.markdown(
                f'<div class="cf-note">依据原文：{c.esc(claim.evidence_text)}</div>',
                unsafe_allow_html=True,
            )
    links = gs.neighbours(node.id, edges)
    if not links:
        c.hint("这条还没有任何连接。可以点上面的「让模型找连接」。")
        return
    st.markdown('<div class="cf-flabel">和它相连的说法</div>', unsafe_allow_html=True)
    for other_id, edge in links:
        other = by_id.get(other_id)
        if other is None:
            continue
        note = f" · {edge.note}" if edge.note else ""
        st.markdown(
            f'<div class="cf-note"><b>{c.esc(edge.label)}</b>'
            f'（{"模型判定" if edge.origin == "model" else "规则"}）'
            f"{c.esc(note)}<br/>{c.esc(other.text)}</div>",
            unsafe_allow_html=True,
        )


def render_graph_block(repo, project, llm) -> None:
    """③ 页的「04 信息图谱」。"""
    project_id = project.id
    confirmed = gs.confirmed_claims(repo, project_id)

    with c.plate("04", "信息图谱", f"已人工确认 {len(confirmed)} 条"):
        if not confirmed:
            c.empty(
                "还没有可入图的说法",
                "图谱只收「已人工确认」的主张：先在下面的主张清单里逐条确认，这里才会出现点。",
            )
            return

        node_rows = repo.list_info_nodes(project_id)
        edge_rows = repo.list_info_edges(project_id)
        nodes, edges = gs.from_rows(node_rows, edge_rows)
        by_id = {node.id: node for node in nodes}

        left, middle, right = st.columns([1, 1, 2])
        build = left.button("从已确认信息建图", key="cf_graph_build", width="stretch")
        link = middle.button("让模型找连接", key="cf_graph_link", width="stretch")
        query = right.text_input(
            "查什么（按词找，找不到就空着）",
            key=SEARCH_KEY,
            placeholder="例如：价格 / 玻料 / 授权",
        )

        if build:
            fresh = gs.build_nodes(confirmed)
            rule = gs.rule_edges(fresh)
            node_data, edge_data = gs.to_rows(fresh, rule)
            total_nodes, total_edges = repo.replace_info_graph(project_id, node_data, edge_data)
            st.session_state.pop(SESSION_KEY, None)
            st.success(f"建好一张图：{total_nodes} 个点、{total_edges} 条规则连接。")
            st.rerun()

        if link:
            if len(nodes) < 2:
                st.error("图里至少要有两个点，才能找连接。先点「从已确认信息建图」。")
            else:
                with st.status("正在让模型看这些说法之间的关系……", expanded=False) as status:
                    try:
                        result = gs.suggest_links(project=project, nodes=nodes, llm=llm)
                    except gs.GraphError as exc:
                        status.update(label="没能生成连接", state="error")
                        st.error(str(exc))
                    else:
                        merged = gs.merge_edges(edges, result.edges)
                        node_data, edge_data = gs.to_rows(nodes, merged)
                        repo.replace_info_graph(project_id, node_data, edge_data)
                        status.update(label=f"模型给了 {len(result.edges)} 条连接", state="complete")
                        st.caption(
                            f"用时 {result.elapsed_ms} ms · 尝试 {result.attempts} 次"
                            + (f" · {result.note}" if result.note else "")
                        )
                        st.rerun()

        if not nodes:
            c.hint("图还没建。点「从已确认信息建图」，把已确认的说法变成点。")
            return

        matched = (
            {node.id for node in gs.search(nodes, query, edges=edges, limit=len(nodes))}
            if query.strip()
            else set()
        )
        visible = [node for node in nodes if not matched or node.id in matched]
        positions = gs.layout(visible, edges)

        selected = st.session_state.get(SESSION_KEY)
        if selected not in by_id:
            selected = None

        st.markdown(
            _svg(visible, edges, positions, selected=selected, matched=matched),
            unsafe_allow_html=True,
        )
        if not edges:
            st.warning(
                f"这批说法来自 {len({n.source_id for n in nodes if n.source_id})} 份不同的资料，"
                "规则连线为 0——点上面的「让模型找连接」，让它看这些说法之间有没有关系。"
            )
        c.hint(
            "实线是规则连接（同一份资料），虚线是模型判定的关系；"
            "红点=当前选中，黑点=搜索命中，赭点=其余。"
            + ("（当前按搜索词只显示命中的点）" if matched else "")
        )

        options = [node.id for node in visible]
        if options:
            picked = st.selectbox(
                "看哪一条的详情",
                options,
                index=0 if selected not in options else options.index(selected),
                format_func=lambda nid: by_id[nid].label,
                key="cf_graph_pick",
            )
            if picked != selected:
                st.session_state[SESSION_KEY] = picked
                selected = picked
            if query.strip() and picked in matched:
                repo.bump_info_hits([picked])
            if selected and selected in by_id:
                _detail(repo, by_id[selected], edges, by_id)
