"""图谱画布：一块可以直接拖的 SVG，装在 `st.components` 的 iframe 里。

为什么是 HTML 而不是 Streamlit 原生图：
- 原生图（altair/plotly）在 30 个节点以上就开始互相压字，也没法拖；
- 交互留在 iframe 内部闭环，不往 Streamlit 回写状态——回写要整页重跑，
  点一个球等两秒、图还会重排，这不是"图"该有的手感。

画布负责"看关系"，下面的文字清单负责"看原句"，两边各管一件事。
点节点的事实（名称/类型/来源）在 iframe 里显示；要在主页面看详情、删节点，
用画布下方的下拉框——那是"编辑"动作，本来就不该在画布上完成。
"""

from __future__ import annotations

import json
from typing import Mapping, Sequence

import streamlit.components.v1 as st_components

from core.enums import ENTITY_LABEL, RELATION_LABEL, EntityType
from core.schemas import GraphEdge, GraphNode

_HEIGHT = 560

PALETTE: dict[EntityType, str] = {
    EntityType.person: "#c8973f",
    EntityType.organization: "#4a7ba7",
    EntityType.place: "#4f9a63",
    EntityType.event: "#b45f5f",
    EntityType.concept: "#7c68a8",
    EntityType.object: "#a08950",
    EntityType.time: "#8a8a8a",
    EntityType.quantity: "#8a8a8a",
    EntityType.other: "#9a9a9a",
}


def _degrees(nodes: Sequence[GraphNode], edges: Sequence[GraphEdge]) -> dict[str, int]:
    deg = {node.id: 0 for node in nodes}
    for edge in edges:
        if edge.from_node in deg:
            deg[edge.from_node] += 1
        if edge.to_node in deg:
            deg[edge.to_node] += 1
    return deg


def _display(node: GraphNode, label_mode: str) -> str:
    """画布上的标签。`name_type` 会在名字后面缀类型，点密集时会显得长。"""
    if label_mode == "name_type":
        return f"{node.name} · {ENTITY_LABEL[node.etype]}"
    return node.name


def _payload(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    positions: Mapping[str, tuple[float, float]],
    *,
    label_mode: str = "name",
    show_edge_labels: bool = True,
) -> dict:
    degree = _degrees(nodes, edges)
    return {
        "nodes": [
            {
                "id": node.id,
                "name": node.name,
                "label": _display(node, label_mode),
                "type": ENTITY_LABEL[node.etype],
                "color": PALETTE.get(node.etype, "#9a9a9a"),
                "desc": node.description,
                "aliases": node.aliases,
                "mentions": node.mention_count,
                "degree": degree.get(node.id, 0),
                "x": round(positions.get(node.id, (480.0, 280.0))[0], 1),
                "y": round(positions.get(node.id, (480.0, 280.0))[1], 1),
            }
            for node in nodes
        ],
        "edges": [
            {
                "from": edge.from_node,
                "to": edge.to_node,
                "label": RELATION_LABEL[edge.rtype],
                "support": edge.support,
                "weight": edge.weight,
            }
            for edge in edges
        ],
        "showEdgeLabels": bool(show_edge_labels),
    }


def legend_html(nodes: Sequence[GraphNode]) -> str:
    """图例：只画这张图里真的出现过的类型，不摆一排没用上的色块。"""
    kinds = sorted({node.etype for node in nodes}, key=lambda item: item.value)
    cells = "".join(
        f'<span class="cf-lg"><i style="background:{PALETTE.get(kind, "#9a9a9a")}"></i>'
        f"{ENTITY_LABEL[kind]}</span>"
        for kind in kinds
    )
    return _LEGEND_CSS + f'<div class="cf-legend">{cells}</div>'


_LEGEND_CSS = (
    "<style>.cf-legend{display:flex;gap:14px;flex-wrap:wrap;margin:.2rem 0 .6rem;"
    "font-size:11.5px;color:#6d6759;font-family:ui-monospace,Menlo,Consolas,monospace}"
    ".cf-lg{display:inline-flex;align-items:center;gap:6px}"
    ".cf-lg i{width:8px;height:8px;border-radius:50%;display:inline-block}</style>"
)


def render(
    nodes: Sequence[GraphNode],
    edges: Sequence[GraphEdge],
    positions: Mapping[str, tuple[float, float]],
    *,
    label_mode: str = "name",
    show_edge_labels: bool = True,
) -> None:
    payload = json.dumps(
        _payload(
            nodes,
            edges,
            positions,
            label_mode=label_mode,
            show_edge_labels=show_edge_labels,
        ),
        ensure_ascii=False,
    ).replace("</", "<\\/")
    st_components.html(_HTML.replace("__DATA__", payload), height=_HEIGHT + 8, scrolling=False)


_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; background:#f7f4ec; color:#23211d;
    font-family: "Songti SC", "Noto Serif SC", Georgia, serif; overflow:hidden; }
  #wrap { position:relative; height:100%; }
  svg { width:100%; height:100%; display:block; cursor:grab; }
  svg.dragging { cursor:grabbing; }
  .edge { stroke:#b9b2a0; stroke-width:1.05; }
  .node circle { stroke:#f7f4ec; stroke-width:2.2; cursor:pointer; }
  .node text { font-size:11.5px; fill:#2b2820; pointer-events:none; }
  .node.dim { opacity:.16; }
  .edge.dim { opacity:.07; }
  .edge-label { font-size:9px; fill:#8a8271; pointer-events:none;
    font-family: ui-monospace, Menlo, Consolas, monospace; }
  .halo { fill:none; stroke:#c8973f; stroke-width:1.2; opacity:.85; }
  #panel {
    position:absolute; right:14px; top:14px; width:250px; max-height:calc(100% - 28px);
    overflow:auto; background:rgba(250,248,241,.94); border:1px solid #ded7c6;
    padding:14px 16px; font-size:12.5px; line-height:1.7;
    opacity:0; transform:translateY(4px); transition:opacity .16s ease, transform .16s ease;
    pointer-events:none;
  }
  #panel.on { opacity:1; transform:none; pointer-events:auto; }
  #panel .t { font-size:10.5px; letter-spacing:.16em; color:#8a8271; }
  #panel h3 { margin:2px 0 6px; font-size:15px; font-weight:600; }
  #panel p { margin:0 0 6px; color:#4a463c; }
  #panel .k { font-size:11px; color:#8a8271; font-family: ui-monospace, Menlo, Consolas, monospace; }
  #hint { position:absolute; left:14px; bottom:10px; font-size:10.5px; color:#8a8271;
    font-family: ui-monospace, Menlo, Consolas, monospace; }
</style>
</head>
<body>
<div id="wrap">
  <svg id="svg" viewBox="0 0 960 560" preserveAspectRatio="xMidYMid meet">
    <g id="edges"></g><g id="nodes"></g>
  </svg>
  <div id="panel"><div class="t" id="p-type">节点</div><h3 id="p-name">—</h3>
    <p id="p-desc"></p><div class="k" id="p-meta"></div></div>
  <div id="hint">拖动节点 · 点击查看 · 空白处取消</div>
</div>
<script>
const DATA = __DATA__;
const NS = "http://www.w3.org/2000/svg";
const svg = document.getElementById("svg");
const byId = Object.fromEntries(DATA.nodes.map(n => [n.id, n]));
const adj = {};
DATA.edges.forEach(e => {
  (adj[e.from] = adj[e.from] || new Set()).add(e.to);
  (adj[e.to] = adj[e.to] || new Set()).add(e.from);
});
function el(tag, attrs) {
  const node = document.createElementNS(NS, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  return node;
}
const defs = el("defs", {});
const marker = el("marker", {id:"arrow", viewBox:"0 0 10 10", refX:"9", refY:"5",
  markerWidth:"5", markerHeight:"5", orient:"auto-start-reverse"});
marker.append(el("path", {d:"M 0 0 L 10 5 L 0 10 z", fill:"#b0a894"}));
defs.append(marker); svg.prepend(defs);

const gEdges = document.getElementById("edges");
const gNodes = document.getElementById("nodes");
const edgeEls = [];
DATA.edges.forEach(e => {
  const a = byId[e.from], b = byId[e.to];
  if (!a || !b) return;
  const line = el("line", {class:"edge", "marker-end":"url(#arrow)"});
  line.dataset.from = e.from; line.dataset.to = e.to;
  gEdges.append(line);
  const label = el("text", {class:"edge-label"});
  label.textContent = DATA.showEdgeLabels ? (e.label || "") : "";
  label.dataset.from = e.from; label.dataset.to = e.to;
  gEdges.append(label);
  edgeEls.push({el: line, label: label, a: e.from, b: e.to});
});
const nodeEls = {};
DATA.nodes.forEach(n => {
  const g = el("g", {class:"node"});
  g.dataset.id = n.id;
  const r = 7 + Math.min(10, n.degree * 1.4 + n.mentions * 0.6);
  g.append(el("circle", {r: r, fill: n.color}));
  const t = el("text", {x: r + 5, y: 4});
  t.textContent = n.label || n.name;
  g.append(t);
  gNodes.append(g);
  nodeEls[n.id] = {g: g, r: r};
});

function draw() {
  DATA.nodes.forEach(n => {
    nodeEls[n.id].g.setAttribute("transform", `translate(${n.x},${n.y})`);
  });
  edgeEls.forEach(item => {
    const a = byId[item.a], b = byId[item.b];
    const dx = b.x - a.x, dy = b.y - a.y;
    const len = Math.hypot(dx, dy) || 1;
    const ra = nodeEls[item.a].r + 1, rb = nodeEls[item.b].r + 5;
    item.el.setAttribute("x1", a.x + dx / len * ra);
    item.el.setAttribute("y1", a.y + dy / len * ra);
    item.el.setAttribute("x2", b.x - dx / len * rb);
    item.el.setAttribute("y2", b.y - dy / len * rb);
    if (item.label) {
      item.label.setAttribute("x", (a.x + b.x) / 2 + 4);
      item.label.setAttribute("y", (a.y + b.y) / 2 - 3);
    }
  });
}
draw();

function clearHighlight() {
  document.querySelectorAll(".node").forEach(n => n.classList.remove("dim"));
  document.querySelectorAll(".edge, .edge-label").forEach(n => n.classList.remove("dim"));
  const halo = svg.querySelector(".halo");
  if (halo) halo.remove();
}
function highlight(id) {
  clearHighlight();
  const keep = adj[id] || new Set();
  document.querySelectorAll(".node").forEach(n => {
    if (n.dataset.id !== id && !keep.has(n.dataset.id)) n.classList.add("dim");
  });
  document.querySelectorAll(".edge, .edge-label").forEach(e => {
    if (e.dataset.from !== id && e.dataset.to !== id) e.classList.add("dim");
  });
  const node = byId[id];
  const src = nodeEls[id];
  svg.append(el("circle", {class:"halo", r: src.r + 4, cx: node.x, cy: node.y}));
  document.getElementById("panel").classList.add("on");
  document.getElementById("p-type").textContent = node.type;
  document.getElementById("p-name").textContent = node.name;
  document.getElementById("p-desc").textContent = node.desc || "（模型未给说明）";
  document.getElementById("p-meta").textContent =
    `提及 ${node.mentions} 次 · 连接 ${node.degree} 条` +
    (node.aliases && node.aliases.length ? ` · 别名：${node.aliases.join("、")}` : "");
}

let drag = null, moved = false;
function toSvg(evt) {
  const rect = svg.getBoundingClientRect();
  return {
    x: (evt.clientX - rect.left) / rect.width * 960,
    y: (evt.clientY - rect.top) / rect.height * 560
  };
}
svg.addEventListener("pointerdown", evt => {
  const g = evt.target.closest(".node");
  if (!g) return;
  const p = toSvg(evt);
  drag = {id: g.dataset.id, dx: p.x - byId[g.dataset.id].x, dy: p.y - byId[g.dataset.id].y};
  moved = false;
  svg.classList.add("dragging");
  svg.setPointerCapture(evt.pointerId);
});
svg.addEventListener("pointermove", evt => {
  if (!drag) return;
  const p = toSvg(evt);
  const node = byId[drag.id];
  node.x = Math.min(940, Math.max(20, p.x - drag.dx));
  node.y = Math.min(540, Math.max(20, p.y - drag.dy));
  moved = true;
  draw();
});
svg.addEventListener("pointerup", () => {
  if (!drag) return;
  const id = drag.id;
  drag = null;
  svg.classList.remove("dragging");
  if (!moved) highlight(id);
});
svg.addEventListener("click", evt => {
  if (!evt.target.closest(".node")) {
    clearHighlight();
    document.getElementById("panel").classList.remove("on");
  }
});
</script>
</body>
</html>"""
