"""可拖动的信息图谱（canvas 版）。

为什么要有这个文件：静态 SVG 只能"看"，看不出「这几条说法之间是有张力的」。
这里把同一份 nodes/edges 画进一块 canvas：拖一颗球，被线连着的球跟着动，线按张力变红，
主球（连接数最多的那条）更大、深红、带磁场弧。**松手即停，不做回弹、不做余振**
——评审桌上没人想看图在抖。

Streamlit 侧的选中/详情仍然走 `st.selectbox`：canvas 只负责画面与拖动，
所以这个组件不需要把点击事件回传给 Python，也就不引入回调复杂度。
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import streamlit.components.v1 as components

from services import graph_service as gs

_HEIGHT = 540

# 关系 → 线色（与 ui/theme.py 的纸/墨/氧化红同一套语言）
_RELATION_COLOR = {
    "same_source": "#8A8375",
    "related": "#6B6459",
    "supports": "#3E6B4A",
    "conflicts": "#9E2B1B",
    "extends": "#5A6B7A",
}


def _degrees(nodes: Sequence[gs.GraphNode], edges: Sequence[gs.GraphEdge]) -> dict[str, int]:
    deg = {node.id: 0 for node in nodes}
    for edge in edges:
        if edge.from_node in deg:
            deg[edge.from_node] += 1
        if edge.to_node in deg:
            deg[edge.to_node] += 1
    return deg


def _payload(
    nodes: Sequence[gs.GraphNode],
    edges: Sequence[gs.GraphEdge],
    positions: dict[str, tuple[float, float]],
    selected: str | None,
    matched: set[str],
    all_edges: Sequence[gs.GraphEdge] | None = None,
) -> dict:
    # 度数用"全部边"算（含同源规则边），否则只画模型边时人人度数为 0，主球就没了
    deg = _degrees(nodes, all_edges if all_edges is not None else edges)
    hub_id = max(deg, key=lambda nid: deg[nid]) if deg else None
    hub_deg = deg.get(hub_id, 0) if hub_id else 0
    # 只有度数明显领先的那颗才算"主球"，否则人人都是主球就等于没有主球
    if hub_deg < 3:
        hub_id = None

    out_nodes = []
    for node in nodes:
        x, y = positions.get(node.id, (0.0, 0.0))
        out_nodes.append(
            {
                "id": node.id,
                "x": round(x, 1),
                "y": round(y, 1),
                "label": (node.label[:18] + "…") if len(node.label) > 18 else node.label,
                "kind": node.kind,
                "src": node.source_id or "",
                "deg": deg.get(node.id, 0),
                "hub": node.id == hub_id,
                "sel": node.id == selected,
                "hit": node.id in matched,
            }
        )

    out_edges = []
    for edge in edges:
        relation = edge.relation if edge.relation in _RELATION_COLOR else "related"
        out_edges.append(
            {
                "a": edge.from_node,
                "b": edge.to_node,
                "w": round(float(edge.weight), 2),
                "c": _RELATION_COLOR[relation],
                "m": edge.origin == "model",
            }
        )

    return {"nodes": out_nodes, "edges": out_edges, "w": 720.0, "h": 460.0}


_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<style>
  html,body{margin:0;height:100%;background:transparent}
  .wrap{position:relative;height:__HEIGHT__px;background:#DCD2BA;border:1px solid rgba(23,20,13,.28);box-shadow:inset 0 0 0 1px rgba(255,255,255,.45),inset 0 10px 26px -18px rgba(23,20,13,.5)}
  canvas{position:absolute;inset:0;width:100%;height:100%;cursor:grab}
  canvas.grab{cursor:grabbing}
  .tip{position:absolute;left:14px;bottom:10px;font:11px/1.5 "Cascadia Mono",Consolas,monospace;
       color:#7A7266;letter-spacing:.04em;pointer-events:none}
</style></head>
<body>
<div class="wrap"><canvas id="cv"></canvas><div class="tip">点球看详情（再点一次取消）· 拖动松手即停</div></div>
<script>
const D = __DATA__;
const cv = document.getElementById('cv'), ctx = cv.getContext('2d');
const DPR = Math.min(2, window.devicePixelRatio || 1);
let W = 0, H = 0, t = 0, held = null, pointer = {x:0,y:0}, calm = 0, frozen = false, hover = null;

const KIND = {factual:'#1E1B16', inference:'#8A5A16', missing_info:'#CDBF9F'};
const KIND_NAME = {factual:'事实', inference:'推断', missing_info:'缺资料'};
const byId = {}; D.nodes.forEach(n => byId[n.id] = n);
D.nodes.forEach(n => { n.vx = 0; n.vy = 0; n.ax = n.x; n.ay = n.y;
  n.r = 7.5 + Math.min(6, n.deg * 0.7) + (n.hub ? 6 : 0); });
const L = D.edges.map(e => ({a: byId[e.a], b: byId[e.b], w: e.w, c: e.c, m: e.m,
  k: 0.004 + 0.022 * e.w, rest: 110 + 40 * (1 - e.w), ten: 0}))
  .filter(e => e.a && e.b);

function resize(){
  const r = cv.parentElement.getBoundingClientRect();
  const nw = Math.round(r.width), nh = Math.round(r.height);
  if (nw < 40 || nh < 40 || (nw === W && nh === H)) return;
  if (W > 0) { const sx = nw / W, sy = nh / H;
    D.nodes.forEach(n => { n.x *= sx; n.ax *= sx; n.y *= sy; n.ay *= sy; }); }
  else { const k = Math.min((nw - 80) / D.w, (nh - 98) / D.h);
    const ox = (nw - D.w * k) / 2, oy = (nh - D.h * k) / 2;
    D.nodes.forEach(n => { n.x = ox + n.x * k; n.ax = n.x;
                           n.y = oy + n.y * k; n.ay = n.y; }); }
  W = nw; H = nh;
  cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
}
window.addEventListener('resize', resize);

function pos(e){ const r = cv.getBoundingClientRect(); return {x: e.clientX - r.left, y: e.clientY - r.top}; }
cv.addEventListener('pointerdown', e => {
  const p = pos(e); let best = null, bd = 1e9;
  D.nodes.forEach(n => { const d = Math.hypot(n.x - p.x, n.y - p.y);
    if (d < n.r + 14 && d < bd) { bd = d; best = n; } });
  if (best) { held = best; pointer = p; frozen = false; calm = 0;
    cv.classList.add('grab'); cv.setPointerCapture(e.pointerId); best.sel = true; }
});
cv.addEventListener('pointermove', e => {
  const p = pos(e);
  if (held) { pointer = p; return; }
  let best = null, bd = 1e9;
  D.nodes.forEach(n => { const d = Math.hypot(n.x - p.x, n.y - p.y);
    if (d < n.r + 10 && d < bd) { bd = d; best = n; } });
  if (best !== hover) { hover = best; frozen = false; calm = 0; }
  cv.style.cursor = best ? 'grab' : 'default';
});
cv.addEventListener('pointerleave', () => { hover = null; });
window.addEventListener('pointerup', () => {
  // 不要回弹：松手就停在落点 —— 速度清零、锚点搬到落点
  if (held) { held.vx = 0; held.vy = 0; held.ax = held.x; held.ay = held.y; }
  held = null; cv.classList.remove('grab');
});

function step(){
  L.forEach(e => {
    const dx = e.b.x - e.a.x, dy = e.b.y - e.a.y;
    const d = Math.hypot(dx, dy) || 1;
    const strain = (d - e.rest) / e.rest;
    e.ten = Math.min(1, Math.abs(strain) * 2.0);
    const f = e.k * (d - e.rest);
    const ux = dx / d, uy = dy / d;
    if (e.a !== held) { e.a.vx += ux * f; e.a.vy += uy * f; }
    if (e.b !== held) { e.b.vx -= ux * f; e.b.vy -= uy * f; }
  });
  D.nodes.forEach(n => {
    n.vx += (n.ax - n.x) * 0.005; n.vy += (n.ay - n.y) * 0.005;
    if (n === held) { n.x += (pointer.x - n.x) * 0.35; n.y += (pointer.y - n.y) * 0.35; return; }
    n.vx *= 0.86; n.vy *= 0.86;
    if (Math.abs(n.vx) < 0.06) n.vx = 0;
    if (Math.abs(n.vy) < 0.06) n.vy = 0;
    n.x += n.vx; n.y += n.vy;
  });
  // 位置分离（硬球不重叠），不给速度冲量，避免"撞一下弹开"
  for (let i = 0; i < D.nodes.length; i++) for (let j = i + 1; j < D.nodes.length; j++) {
    const a = D.nodes[i], b = D.nodes[j];
    let dx = b.x - a.x, dy = b.y - a.y; let d = Math.hypot(dx, dy);
    const min = a.r + b.r + 4;
    if (d > 0 && d < min) { const push = (min - d) / 2, ux = dx / d, uy = dy / d;
      if (a !== held) { a.x -= ux * push; a.y -= uy * push; }
      if (b !== held) { b.x += ux * push; b.y += uy * push; } }
  }
  D.nodes.forEach(n => { n.x = Math.max(n.r + 8, Math.min(W - n.r - 8, n.x));
                         n.y = Math.max(n.r + 8, Math.min(H - n.r - 8, n.y)); });
}

function halos(){
  const g = {};
  D.nodes.forEach(n => { (g[n.src] = g[n.src] || []).push(n); });
  Object.keys(g).forEach(k => {
    const m = g[k]; if (!k || m.length < 2) return;
    const cx = m.reduce((s, n) => s + n.x, 0) / m.length;
    const cy = m.reduce((s, n) => s + n.y, 0) / m.length;
    const rr = Math.max(...m.map(n => Math.hypot(n.x - cx, n.y - cy))) + 26;
    ctx.beginPath(); ctx.arc(cx, cy, rr, 0, 7);
    ctx.strokeStyle = 'rgba(23,20,13,.15)'; ctx.lineWidth = 1;
    ctx.setLineDash([2, 6]); ctx.stroke(); ctx.setLineDash([]);
    ctx.font = '10px "Cascadia Mono",Consolas,monospace';
    ctx.fillStyle = 'rgba(23,20,13,.38)';
    ctx.fillText(k, cx - rr + 6, cy - rr + 13);
  });
}

function draw(){
  ctx.clearRect(0, 0, W, H);
  halos();
  L.forEach(e => {
    const ten = e.m ? Math.max(0.12, e.ten) : 0.16;
    ctx.beginPath(); ctx.moveTo(e.a.x, e.a.y); ctx.lineTo(e.b.x, e.b.y);
    ctx.strokeStyle = e.m
      ? 'rgba(158,43,27,' + (0.28 + 0.55 * ten).toFixed(2) + ')'
      : 'rgba(23,20,13,' + (0.1 + 0.12 * e.w).toFixed(2) + ')';
    ctx.lineWidth = 0.7 + 2.4 * e.w; ctx.stroke();
  });
  const many = D.nodes.length > 12;
  D.nodes.forEach(n => {
    if (n.hub) {
      const g = ctx.createRadialGradient(n.x, n.y, n.r * .2, n.x, n.y, n.r * 3.2);
      g.addColorStop(0, 'rgba(158,43,27,.42)'); g.addColorStop(1, 'rgba(158,43,27,0)');
      ctx.fillStyle = g; ctx.beginPath(); ctx.arc(n.x, n.y, n.r * 3.2, 0, 7); ctx.fill();
      for (let i = 0; i < 3; i++) {
        ctx.beginPath(); ctx.arc(n.x, n.y, n.r + 8 + i * 7, t / 40 + i, t / 40 + i + 1.9);
        ctx.strokeStyle = 'rgba(158,43,27,' + (0.3 - i * .07).toFixed(2) + ')';
        ctx.lineWidth = 1.2; ctx.stroke();
      }
    }
    const base = KIND[n.kind] || '#4A443A';
    const fill = (n.hub || n.sel) ? '#9E2B1B' : base;
    ctx.beginPath(); ctx.arc(n.x, n.y, n.r, 0, 7);
    ctx.fillStyle = fill; ctx.fill();
    if (n.kind === 'missing_info') {
      ctx.setLineDash([2, 3]); ctx.strokeStyle = 'rgba(158,43,27,.85)'; ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.arc(n.x, n.y, n.r + 3.5, 0, 7); ctx.stroke(); ctx.setLineDash([]);
    }
    if (n.sel || n.hub) { ctx.strokeStyle = 'rgba(158,43,27,.55)'; ctx.lineWidth = 2; ctx.stroke(); }
    const show = n.sel || n.hit || n.hub || n === hover || n.top || (!many && n.deg >= 3);
    if (show) {
      ctx.font = '11.5px "Microsoft YaHei","PingFang SC",sans-serif';
      ctx.textAlign = 'center';
      const ly = n.hub ? n.y - n.r - 12 : (n.y - n.r - 8);
      ctx.lineWidth = 3.2; ctx.strokeStyle = 'rgba(241,235,222,.92)';
      ctx.strokeText(n.label, n.x, ly);
      ctx.fillStyle = n.hub ? '#8A2415' : '#17140D';
      ctx.fillText(n.label, n.x, ly);
      ctx.textAlign = 'start';
    }
  });
  legend();
}

function legend(){
  const items = [['事实', KIND.factual], ['推断', KIND.inference], ['缺资料', KIND.missing_info]];
  let y = H - 16; let x;
  ctx.font = '10.5px "Cascadia Mono",Consolas,monospace';
  ctx.textAlign = 'start';
  const widths = items.map(([name]) => ctx.measureText(name).width);
  let total = items.reduce((sum, _, i) => sum + 13 + widths[i] + 18, 0) - 18;
  x = W - 16 - total;
  items.forEach(([name, col], i) => {
    ctx.beginPath(); ctx.arc(x + 4, y - 3.5, 4, 0, 7); ctx.fillStyle = col; ctx.fill();
    ctx.strokeStyle = 'rgba(23,20,13,.35)'; ctx.lineWidth = 1; ctx.stroke();
    ctx.fillStyle = 'rgba(23,20,13,.62)'; ctx.fillText(name, x + 13, y);
    x += 13 + widths[i] + 18;
  });
}

function loop(){
  resize();
  if (W > 40 && H > 40) {
    t++;
    if (!frozen) {
      step();
      let mv = 0;
      D.nodes.forEach(n => { mv = Math.max(mv, Math.hypot(n.x - (n.px ?? n.x), n.y - (n.py ?? n.y)));
        n.px = n.x; n.py = n.y; });
      if (!held && mv < 0.5) { calm++; if (calm > 20) { frozen = true;
        D.nodes.forEach(n => { n.vx = 0; n.vy = 0; }); } } else { calm = 0; }
    }
    draw();
  }
  requestAnimationFrame(loop);
}
loop();
</script></body></html>"""


def render(
    nodes: Sequence[gs.GraphNode],
    edges: Sequence[gs.GraphEdge],
    positions: dict[str, tuple[float, float]],
    *,
    selected: str | None = None,
    matched: set[str] | None = None,
    all_edges: Sequence[gs.GraphEdge] | None = None,
) -> None:
    """画一块可拖动的图谱。坐标取自 `gs.layout()`，物理在浏览器里跑。"""
    payload = _payload(nodes, edges, positions, selected, matched or set(), all_edges)
    html = (
        _HTML.replace("__HEIGHT__", str(_HEIGHT))
        .replace("__DATA__", json.dumps(payload, ensure_ascii=False))
    )
    components.html(html, height=_HEIGHT, scrolling=False)
