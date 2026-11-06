"""信息图谱的界面：一张 SVG 图 + 一个能点开看的详情面板。

没有用图数据库或可视化库：点只有几十个，纯 Python 算坐标、直接出 SVG，
省掉依赖，也省掉"浏览器里再跑一遍布局"的不确定性。
"""

from __future__ import annotations

import contextlib

import html
from typing import Sequence

import streamlit as st

from core.enums import ReviewStatus
from services import embedding_service as es
from services import graph_service as gs
from ui import components as c
from ui import graph_motion

SESSION_KEY = "cf_graph_node"
SEARCH_KEY = "cf_graph_query"

# 语义检索的开关与连接参数：全部只活在会话里，关掉标签页就没。
EMBED_ON = "cf_embed_on"
EMBED_KEY = "cf_embed_key"
EMBED_BASE = "cf_embed_base"
EMBED_MODEL = "cf_embed_model"
VIEW_MODEL_ONLY = "cf_graph_model_only"
VIEW_FOCUS = "cf_graph_focus"


def _cfg() -> dict | None:
    """打开且填了密钥才返回配置；否则返回 None，界面退回关键词模式。"""
    if not st.session_state.get(EMBED_ON):
        return None
    key = (st.session_state.get(EMBED_KEY) or "").strip()
    if not key:
        return None
    return {
        "key": key,
        "base": (st.session_state.get(EMBED_BASE) or es.DEFAULT_BASE_URL).strip(),
        "model": (st.session_state.get(EMBED_MODEL) or es.DEFAULT_MODEL).strip(),
    }


def _embed_form() -> None:
    on = bool(st.session_state.get(EMBED_ON))
    label = "语义检索：用向量找相似说法（可选，会出网）" if not on else "语义检索：已开启（点开可改）"
    with st.expander(label, expanded=False):
        st.caption(
            "开起来以后，图谱建图时会给每个点算一个向量，查询先按向量找近邻，"
            "再让模型只判这些近邻之间的关系——比让它把几十条说法全读一遍省得多。"
            "代价是：说法正文会发到下面这个地址，会计进侧栏的「出网」次数。"
        )
        with st.form("cf_embed_form", border=False):
            st.checkbox("开启语义检索", key=EMBED_ON)
            base = st.text_input(
                "服务地址（OpenAI 兼容）", value=st.session_state.get(EMBED_BASE, es.DEFAULT_BASE_URL)
            )
            model = st.text_input("向量模型", value=st.session_state.get(EMBED_MODEL, es.DEFAULT_MODEL))
            key = st.text_input(
                "密钥（只存这次会话，不写文件、不进日志）", type="password", value=""
            )
            submitted = st.form_submit_button("保存设置")
        if submitted:
            st.session_state[EMBED_BASE] = base.strip() or es.DEFAULT_BASE_URL
            st.session_state[EMBED_MODEL] = model.strip() or es.DEFAULT_MODEL
            if key.strip():
                st.session_state[EMBED_KEY] = key.strip()
            cfg = _cfg()
            if cfg is None:
                st.info("已保存地址与模型，但还没密钥——语义检索暂时不会生效。")
            else:
                st.success("语义检索已开启：建图时会算向量，查询走向量近邻。")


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


def _degrees(nodes: Sequence[gs.GraphNode], edges: Sequence[gs.GraphEdge]) -> dict[str, int]:
    degree = {node.id: 0 for node in nodes}
    for edge in edges:
        if edge.from_node in degree:
            degree[edge.from_node] += 1
        if edge.to_node in degree:
            degree[edge.to_node] += 1
    return degree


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

    degree = _degrees(nodes, edges)
    busiest = sorted(degree.values(), reverse=True)[:5]
    label_all = len(nodes) <= 12

    # 同源关系不画成线：一个簇里两两相连，30 条点就是一张蜘蛛网。
    # 改成给每个来源画一个淡淡的圈 + 角标，谁出自同一份资料一眼就看出来。
    clusters: dict[str, list[tuple[float, float]]] = {}
    for node in nodes:
        clusters.setdefault(node.source_id or "未挂来源", []).append(positions[node.id])
    for key, points in clusters.items():
        if len(points) < 2:
            continue
        mx = sum(pt[0] for pt in points) / len(points)
        my = sum(pt[1] for pt in points) / len(points)
        radius = max(26.0, max(((pt[0] - mx) ** 2 + (pt[1] - my) ** 2) ** 0.5 for pt in points) + 14)
        parts.append(
            f'<circle cx="{mx:.1f}" cy="{my:.1f}" r="{radius:.1f}" fill="none" '
            f'stroke="rgba(23,20,13,.16)" stroke-width="1" stroke-dasharray="2 6"/>'
        )
        parts.append(
            f'<text x="{mx - radius * 0.72:.1f}" y="{my - radius * 0.72:.1f}" text-anchor="middle" '
            f'font-family="Cascadia Mono, Consolas, monospace" font-size="11" '
            f'fill="#8A8375">{html.escape(key)}</text>'
        )

    for edge in edges:
        if edge.origin != "model":
            continue  # 同源边已经用簇圈表达，不再逐条画线
        a = positions.get(edge.from_node)
        b = positions.get(edge.to_node)
        if not a or not b:
            continue
        touched = selected in (edge.from_node, edge.to_node)
        model = edge.origin == "model"
        # 权重直接变成线宽与深浅：0.4 的弱关联不该和 0.9 的强关联长一个样。
        width = 0.7 + 2.4 * max(0.0, min(1.0, edge.weight))
        if touched:
            width += 1.0
        opacity = 0.22 + 0.55 * max(0.0, min(1.0, edge.weight))
        if touched:
            opacity = 0.95
        dash = ' stroke-dasharray="5 4"' if model else ""
        parts.append(
            f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" '
            f'stroke="{_EDGE_STROKE.get(edge.relation, "#6B6459")}" '
            f'stroke-width="{width:.2f}" stroke-opacity="{opacity:.2f}"{dash}/>'
        )

    for node in nodes:
        x, y = positions[node.id]
        is_sel = node.id == selected
        is_hit = node.id in matched
        fill = "#9E2B1B" if is_sel else ("#17140D" if is_hit else "#4A4237")
        base = 6.0 + 0.9 * min(degree.get(node.id, 0), 8)
        radius = base + (3.5 if is_sel else (2.0 if is_hit else 0.0))
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" fill="{fill}" '
            f'stroke="#F1EBDE" stroke-width="1.5"><title>'
            f"{html.escape(node.text)}</title></circle>"
        )
        # 点多的时候全标必然糊成一团：只标选中的、搜索命中的、以及连接最多的几个。
        show_label = label_all or is_sel or is_hit or degree.get(node.id, 0) in busiest
        if show_label:
            label = node.text if len(node.text) <= 12 else node.text[:12] + "…"
            parts.append(
                f'<text x="{x:.1f}" y="{y - radius - 8:.1f}" text-anchor="middle" '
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
        _embed_form()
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
            f'（{"模型判定" if edge.origin == "model" else "规则"} · 权重 {edge.weight:.2f}）'
            f"{c.esc(note)}<br/>{c.esc(other.text)}</div>",
            unsafe_allow_html=True,
        )


@contextlib.contextmanager
def _wrap(page: bool, count: int):
    """独立成页时不再套一层编号小节；留在 ③ 页时仍然是一块「04」。"""
    if page:
        yield
    else:
        with c.plate("04", "信息图谱", f"已人工确认 {count} 条"):
            yield


def render_graph_block(repo, project, llm, *, page: bool = False) -> None:
    project_id = project.id
    confirmed = gs.confirmed_claims(repo, project_id)
    with _wrap(page, len(confirmed)):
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
            note = f"建好一张图：{total_nodes} 个点、{total_edges} 条规则连接。"
            cfg = _cfg()
            if cfg is not None:
                with st.status("正在给这些说法算向量……", expanded=False) as status:
                    try:
                        vectors = es.embed_texts(
                            [node.text for node in fresh],
                            api_key=cfg["key"],
                            base_url=cfg["base"],
                            model=cfg["model"],
                        )
                    except es.EmbeddingError as exc:
                        status.update(label="向量没算成，先用关键词", state="error")
                        st.warning(str(exc))
                    else:
                        repo.save_info_embeddings(
                            project_id,
                            {node.id: es.pack(vec) for node, vec in zip(fresh, vectors)},
                        )
                        status.update(label=f"算了 {len(vectors)} 条向量", state="complete")
                        note += f" 向量 {len(vectors)} 条已存。"
            st.success(note)
            st.rerun()

        if link:
            if len(nodes) < 2:
                st.error("图里至少要有两个点，才能找连接。先点「从已确认信息建图」。")
            else:
                cfg = _cfg()
                feed = list(nodes)
                picked_note = ""
                if cfg is not None:
                    vecs = [es.unpack(row.get("embedding")) for row in node_rows]
                    valid = [(node, vec) for node, vec in zip(nodes, vecs) if vec]
                    if len(valid) >= 2:
                        pairs = es.candidate_pairs(
                            [node.id for node, _ in valid], [vec for _, vec in valid]
                        )
                        if pairs:
                            keep = {valid[i][0].id for i, j, _ in pairs} | {
                                valid[j][0].id for i, j, _ in pairs
                            }
                            feed = [node for node in nodes if node.id in keep]
                            picked_note = (
                                f"语义先筛出 {len(pairs)} 对近邻，只把 {len(feed)} 条相关说法交给模型。"
                            )
                        else:
                            picked_note = "语义没筛出足够近的说法，按全部节点交给模型。"

                with st.status("正在让模型看这些说法之间的关系……", expanded=False) as status:
                    try:
                        result = gs.suggest_links(project=project, nodes=feed, llm=llm)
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
                            + (f" · {picked_note}" if picked_note else "")
                        )
                        st.rerun()

        if not nodes:
            c.hint("图还没建。点「从已确认信息建图」，把已确认的说法变成点。")
            return

        matched: set[str] = set()
        if query.strip():
            cfg = _cfg()
            done = False
            if cfg is not None:
                vecs = {row["id"]: es.unpack(row.get("embedding")) for row in node_rows}
                have = [node for node in nodes if vecs.get(node.id)]
                if have:
                    try:
                        query_vec = es.embed_texts(
                            [query], api_key=cfg["key"], base_url=cfg["base"], model=cfg["model"]
                        )[0]
                    except es.EmbeddingError as exc:
                        st.warning(f"{exc}（这次退回关键词）")
                    else:
                        ranked = es.rank_by_query([vecs[node.id] for node in have], query_vec)
                        matched = {have[index].id for index, _ in ranked}
                        done = True
                        if not matched:
                            st.info("向量没找到够近的说法；清空关键词可看全图。")
            if not done:
                matched = {
                    node.id for node in gs.search(nodes, query, edges=edges, limit=len(nodes))
                }
        visible = [node for node in nodes if not matched or node.id in matched]

        v1, v2 = st.columns([1, 3])
        focus = v1.toggle("只看选中点的一圈", key=VIEW_FOCUS)
        v2.caption("点在一簇里挤的时候，勾上这个就只看跟它直接相连的那几条。")

        draw_edges = [edge for edge in edges if edge.origin == "model"]
        if focus and st.session_state.get(SESSION_KEY):
            centre = st.session_state[SESSION_KEY]
            keep = {centre} | {other for other, _ in gs.neighbours(centre, edges)}
            visible = [node for node in visible if node.id in keep]
            draw_edges = [
                edge
                for edge in draw_edges
                if edge.from_node in keep and edge.to_node in keep
            ]

        positions = gs.layout(visible, draw_edges)

        # 画布点击会把 node id 写进 ?gn=... 再重跑一次；这里认领它，
        # 让画布的选中态、下方详情、【只看选中点的一圈】三处指向同一条说法。
        clicked = st.query_params.get("gn")
        if clicked is not None:
            # 空串代表「再点一次同一颗」：清掉选中，回到最初的视图
            if clicked and clicked in by_id:
                st.session_state[SESSION_KEY] = clicked
            else:
                st.session_state.pop(SESSION_KEY, None)
            st.query_params.clear()
        selected = st.session_state.get(SESSION_KEY)
        if selected not in by_id:
            selected = None

        graph_motion.render(
            visible,
            draw_edges,
            positions,
            selected=selected,
            matched=matched,
            all_edges=edges,
        )
        if not edges:
            st.warning(
                f"这批说法来自 {len({n.source_id for n in nodes if n.source_id})} 份不同的资料，"
                "规则连线为 0——点上面的「让模型找连接」，让它看这些说法之间有没有关系。"
            )
        c.hint(
            "虚线圈 = 同一份资料里的说法；连线 = 模型判定的关系（越粗权重越高）；"
            "球的颜色 = 这条说法的自动分类（事实 / 推断 / 缺资料），缺资料带一圈红虚线；"
            "大红球 = 连接最多的一条，红点 = 当前选中。"
            + ("（当前按搜索词只显示命中的点）" if matched else "")
        )

        # 文字版清单：球看不全的东西在这里看全，点球时对应行前面标 ▶
        c.hint("文字版清单 —— 点上面的球，这里会指到同一条（▶ 是当前选中）")
        kind_label = {"factual": "事实", "inference": "推断", "missing_info": "缺资料"}
        lines = []
        for node in visible:
            hit = node.id == selected
            text = node.text if len(node.text) <= 34 else node.text[:34] + "…"
            mark = "▶" if hit else "&nbsp;&nbsp;"
            color = "var(--cf-oxide,#9E2B1B)" if hit else "var(--cf-ink-2,#4A443A)"
            weight = "600" if hit else "400"
            lines.append(
                '<div style="display:flex;gap:12px;align-items:baseline;'
                'padding:6px 0;border-bottom:1px solid rgba(23,20,13,.10);'
                f'color:{color};font-weight:{weight}">'
                f'<span style="flex:0 0 66px;font-family:var(--cf-mono,monospace);'
                'font-size:11px;letter-spacing:.04em">'
                f'{mark}{node.source_id or "—"}</span>'
                f'<span style="flex:0 0 56px;font-size:12px">'
                f'{kind_label.get(node.kind, "事实")}</span>'
                '<span style="flex:1 1 auto;min-width:0;font-size:13px;line-height:1.5;'
                'word-break:break-all;white-space:normal">'
                f'{text}</span></div>'
            )
        st.markdown(
            '<div style="max-width:100%;overflow:hidden">' + "".join(lines) + "</div>",
            unsafe_allow_html=True,
        )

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
