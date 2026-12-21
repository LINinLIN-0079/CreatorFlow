"""可拖动的信息图谱（HTML 版画布）。

这两套读法都来自旧版设计稿（`graph-neuron.html`）的工程化落地：

- **2D 力导向**：同一簇的说法用虚线椭圆圈起来，簇内弹簧收紧、簇间斥力推开；
  拖一颗球，连着的会跟过来，松手即停（不做回弹、不做余振——评审桌上没人想看图在抖）。
- **3D 星图**：同样的数据换一套读法，簇铺在水平盘面上转起来看，深度雾 + 随距离收放的
  星点，一眼能看出「哪几簇在说话、哪一簇最密」。
- **点一颗球，右侧出档案**：类型、提及次数、说明、别名、以及它这一圈的关联（点关联可以跳过去）。

数据只有一个来源：`services/graph_service.py` 的 nodes/edges。这里不重新算布局，
初始坐标直接吃 `gs.layout()` 的结果——Python 那边已经分好簇了，浏览器里的力学只做"松一松"，
两边的分组口径因此不会打架（簇的 key 用的就是 `layout()` 的同一套规则）。

选中/详情在画布内部闭环，不回写 Streamlit 状态：回写要走一次整页重载，点一颗球等一两秒、
图还会重排——这不是"图"该有的手感。下面那份文字版清单仍然由 Streamlit 渲染：
图看关系，清单看名字与缺口。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import streamlit as st

from core.enums import ENTITY_LABEL, RELATION_LABEL, EntityType, RelationType
from services import graph_service as gs

# 640 是"能看清簇、又不把下面的文字清单挤到首屏之外"的折中。
_HEIGHT = 640
# 面板宽度要和 _HTML 里 #panel 的 width 一致：画布的视觉中心要按"剩下的宽度"算。
_PANEL_PX = 316

# 纸面压饱和、靠明度与描边区分；深空必须自发光，否则整片糊掉。只提亮不改色相——
# 两套主题读起来是同一张图，不是两张。
_PAPER: dict[str, str] = {
    "person": "#8A5A16",
    "organization": "#3E5C7A",
    "place": "#3E6B4A",
    "event": "#7A4A6B",
    "concept": "#5A5470",
    "object": "#6B5A3E",
    "time": "#6E6A60",
    "quantity": "#8A7A50",
    "other": "#7A7466",
}
_SPACE: dict[str, str] = {
    "person": "#FFC46B",
    "organization": "#83B9FF",
    "place": "#7BE39B",
    "event": "#E0A6F5",
    "concept": "#B9A6F0",
    "object": "#D8C08A",
    "time": "#A9B3C4",
    "quantity": "#E8D48A",
    "other": "#9AA6B8",
}
_REL_PAPER: dict[str, str] = {
    "part_of": "#6E6A60",
    "participates": "#3E5C7A",
    "located_in": "#3E6B4A",
    "owns": "#6E6A60",
    "influences": "#5A5470",
    "causes": "#8A5A16",
    "related": "#6B6459",
    "opposes": "#9E2B1B",
}
_REL_SPACE: dict[str, str] = {
    "part_of": "#A9B3C4",
    "participates": "#83B9FF",
    "located_in": "#7BE39B",
    "owns": "#A9B3C4",
    "influences": "#B9A6F0",
    "causes": "#FFC46B",
    "related": "#8FA8C8",
    "opposes": "#FF8A7A",
}


def _degrees(nodes: Sequence[gs.GraphNode], edges: Sequence[gs.GraphEdge]) -> dict[str, int]:
    """度数用**全部边**算，否则只画一部分边时人人度数为 0，主球就没了。"""
    deg = {node.id: 0 for node in nodes}
    for edge in edges:
        if edge.from_node in deg:
            deg[edge.from_node] += 1
        if edge.to_node in deg:
            deg[edge.to_node] += 1
    return deg


def _clip(text: str, limit: int = 14) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[:limit]}…"


def _cluster_key(node: gs.GraphNode, cluster: str) -> str:
    """与 `gs.layout()` 同款口径：按类型，或按第一条来源消息。"""
    if cluster == "message":
        return node.message_ids[0] if node.message_ids else "未记录来源"
    return node.etype.value


def _cluster_name(key: str, cluster: str, titles: Mapping[str, str]) -> str:
    if cluster == "message":
        return _clip(titles.get(key, "") or key, 18)
    try:
        return ENTITY_LABEL[EntityType(key)]
    except ValueError:  # 老数据里可能有已废弃的类型，不能因此让整页炸掉
        return key


def _kinds(nodes: Sequence[gs.GraphNode]) -> list[dict]:
    seen: list[EntityType] = []
    for node in nodes:
        if node.etype not in seen:
            seen.append(node.etype)
    order = list(EntityType)
    return [
        {
            "k": etype.value,
            "name": ENTITY_LABEL[etype],
            "paper": _PAPER.get(etype.value, "#7A7466"),
            "space": _SPACE.get(etype.value, "#9AA6B8"),
        }
        for etype in sorted(seen, key=order.index)
    ]


def _rels(edges: Sequence[gs.GraphEdge]) -> list[dict]:
    seen: list[RelationType] = []
    for edge in edges:
        if edge.rtype not in seen:
            seen.append(edge.rtype)
    order = list(RelationType)
    return [
        {
            "k": rtype.value,
            "name": RELATION_LABEL[rtype],
            "paper": _REL_PAPER.get(rtype.value, "#6B6459"),
            "space": _REL_SPACE.get(rtype.value, "#8FA8C8"),
        }
        for rtype in sorted(seen, key=order.index)
    ]


def _payload(
    nodes: Sequence[gs.GraphNode],
    edges: Sequence[gs.GraphEdge],
    positions: Mapping[str, tuple[float, float]],
    selected: str | None,
    matched: set[str],
    all_edges: Sequence[gs.GraphEdge] | None,
    cluster: str,
    titles: Mapping[str, str],
    label_mode: str,
    extras: Mapping[str, Mapping[str, str]] | None = None,
) -> dict:
    """把 Python 的图折成前端要吃的形状（键名压短，60 个点的 JSON 别写成说明书）。"""
    deg = _degrees(nodes, all_edges if all_edges is not None else edges)
    archive = extras or {}

    out_nodes = []
    for node in nodes:
        x, y = positions.get(node.id, (0.0, 0.0))
        label = node.name
        if label_mode == "type":
            label = f"{node.name} · {ENTITY_LABEL[node.etype]}"
        out_nodes.append(
            {
                "id": node.id,
                "x": round(x, 1),
                "y": round(y, 1),
                "t": node.name,            # 面板标题
                "l": _clip(label),         # 画布标签
                "k": node.etype.value,     # 分类键：决定颜色与图例
                "s": _cluster_key(node, cluster),
                "d": deg.get(node.id, 0),
                "sel": node.id == selected,
                "hit": node.id in matched,
                "hollow": node.etype == EntityType.other,
                "desc": node.description or "",
                "al": "、".join(node.aliases[:4]),
                "m": node.mention_count,
                # 键名不能叫 x/y：那是坐标，字典会把它覆盖成别的东西，整张图就不见了。
                "ext": dict(archive.get(node.key, {})),
            }
        )

    out_edges = [
        {
            "a": edge.from_node,
            "b": edge.to_node,
            "w": round(float(edge.weight), 2),
            "r": edge.rtype.value,
            "o": "model",
            "n": edge.description or "",
        }
        for edge in edges
    ]

    # 簇由 Python 定，前端不再重新聚类：图例、面板、虚线椭圆必须和 layout() 说同一件事。
    order: list[str] = []
    for node in nodes:
        key = _cluster_key(node, cluster)
        if key not in order:
            order.append(key)
    clusters = [{"id": key, "name": _cluster_name(key, cluster, titles)} for key in order]

    return {
        "nodes": out_nodes,
        "edges": out_edges,
        "clusters": clusters,
        "kinds": _kinds(nodes),
        "rels": _rels(edges),
    }


def _html(payload: dict) -> str:
    """拼出整页。JSON 里的 `<` 一律转义：实体名来自资料与模型，不能让它跳出 <script>。"""
    data = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    return _HTML.replace("__PANEL__", str(_PANEL_PX)).replace("__DATA__", data)


def render(
    nodes: Sequence[gs.GraphNode],
    edges: Sequence[gs.GraphEdge],
    positions: Mapping[str, tuple[float, float]],
    *,
    cluster: str = "type",
    selected: str | None = None,
    matched: set[str] | None = None,
    all_edges: Sequence[gs.GraphEdge] | None = None,
    titles: Mapping[str, str] | None = None,
    label_mode: str = "name",
    extras: Mapping[str, Mapping[str, str]] | None = None,
) -> None:
    """画一块可拖动的图谱（2D 力导向 / 3D 星图）。坐标取自 `gs.layout()`。"""
    payload = _payload(
        nodes,
        edges,
        positions,
        selected,
        matched or set(),
        all_edges,
        cluster,
        titles or {},
        label_mode,
        extras,
    )
    st.iframe(_html(payload), height=_HEIGHT)


_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  /* 纸面与深空两套主题：切 3D 时外层 UI 一起换，纸白顶栏压在星图上是贴纸 */
  :root{
    --bg0:#F1EBDE; --bg1:#E4DCC8; --card:#F7F2E6;
    --ink:#17140D; --ink2:#4F4835; --ink3:#6F6857;
    --line:rgba(23,20,13,.24); --line2:rgba(23,20,13,.12); --hover:rgba(23,20,13,.07);
    --focus:#9E2B1B; --wash:rgba(243,238,227,.95);
    --mono:"Cascadia Mono",Consolas,"Courier New",monospace;
    --sans:"Microsoft YaHei UI","Microsoft YaHei","PingFang SC",system-ui,sans-serif;
    --ease:cubic-bezier(.2,.7,.2,1);
  }
  body.space{
    --bg0:#04070F; --bg1:#010206; --card:#0A1120;
    --ink:#E9EFFA; --ink2:#93A0B5; --ink3:#8B99AE;
    --line:rgba(126,168,236,.28); --line2:rgba(126,168,236,.14); --hover:rgba(126,168,236,.10);
    --focus:#C4F566; --wash:rgba(4,7,15,.92);
  }
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;overflow:hidden;background:var(--bg0)}
  body{
    color:var(--ink); font:13px/1.5 var(--sans); font-variant-numeric:tabular-nums;
    -webkit-font-smoothing:antialiased;
    transition:background-color .34s var(--ease),color .34s var(--ease);
  }
  /* 一圈发丝线：3D 深空压在米色纸面上，没有边界就像贴了一块黑胶布 */
  body::after{
    content:"";position:absolute;inset:0;pointer-events:none;z-index:9;
    border:1px solid var(--line);
  }
  #cv{position:absolute;inset:0;width:100%;height:100%;display:block;cursor:crosshair;touch-action:none}
  #cv.dragging{cursor:grabbing}
  #cv.pointing{cursor:pointer}
  button{font:inherit;color:inherit;background:none;border:0;cursor:pointer}
  button:active{transform:translateY(1px)}
  button:focus-visible{outline:2px solid var(--ink);outline-offset:2px}

  /* ── 顶栏：浮在画布上，只放"看这张图"要用的三样东西 ───────────── */
  .bar{
    position:absolute;left:0;right:0;top:0;height:58px;z-index:5;
    display:flex;align-items:center;gap:12px;padding:0 14px;
    background:linear-gradient(to bottom,var(--wash) 68%,transparent);
    pointer-events:none; transition:background .34s var(--ease);
  }
  .bar > *{pointer-events:auto}
  .grow{flex:1}
  .seg{display:flex;border:1px solid var(--line);background:var(--card)}
  .seg button{
    font-size:11.5px;letter-spacing:.02em;padding:6px 12px;color:var(--ink3);
    transition:background-color .18s var(--ease),color .18s var(--ease);
  }
  .seg button+button{border-left:1px solid var(--line)}
  .seg button.on{background:var(--ink);color:var(--bg0)}
  .seg button:hover:not(.on){background:var(--hover);color:var(--ink)}
  .stat{font-family:var(--mono);font-size:10.5px;color:var(--ink3);white-space:nowrap}
  .stat b{color:var(--ink);font-weight:400}
  .btn{
    font-size:11.5px;color:var(--ink3);border:1px solid var(--line);background:var(--card);
    padding:6px 10px;transition:background-color .18s var(--ease),color .18s var(--ease);
  }
  .btn:hover{background:var(--hover);color:var(--ink)}

  /* ── 详情面板 ─────────────────────────────────────────────── */
  #panel{
    position:absolute;top:0;right:0;bottom:0;width:__PANEL__px;z-index:6;
    background:var(--card);border-left:1px solid var(--line);
    transform:translateX(100%);padding:16px 18px 26px;overflow-y:auto;
    transition:transform .26s var(--ease),background-color .34s var(--ease),
               border-color .34s var(--ease);
  }
  #panel.open{transform:none}
  #panel::-webkit-scrollbar{width:7px}
  #panel::-webkit-scrollbar-thumb{background:var(--line2)}
  .ph{display:flex;align-items:flex-start;gap:10px}
  .ph h2{margin:0;font-size:16px;line-height:1.6;font-weight:650;letter-spacing:-.2px}
  .ph .x{
    flex:none;width:24px;height:24px;line-height:1;font-size:15px;color:var(--ink3);
    border:1px solid var(--line);transition:background-color .18s var(--ease),color .18s var(--ease);
  }
  .ph .x:hover{background:var(--hover);color:var(--ink)}
  .tags{display:flex;flex-wrap:wrap;gap:5px;margin:10px 0 4px}
  .tag{
    display:inline-flex;align-items:center;gap:5px;font-family:var(--mono);font-size:10px;
    padding:2px 6px;border:1px solid var(--line2);color:var(--ink2);
  }
  .tag i{width:6px;height:6px;border-radius:50%;display:block}
  .sec{
    margin:16px 0 6px;font-family:var(--mono);font-size:9.5px;letter-spacing:.16em;
    text-transform:uppercase;color:var(--ink3);
  }
  .kv{display:grid;grid-template-columns:56px minmax(0,1fr);gap:5px 10px;margin:0;
      font-family:var(--mono);font-size:11px}
  .kv dt{color:var(--ink3)}
  .kv dd{margin:0;color:var(--ink2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  /* 说明默认只露一行摘要，点「展开」看全文：长说明不该把面板撑成一面墙 */
  .kv dd.pdesc{white-space:normal;line-height:1.65}
  .kv dd.pdesc .dmore{
    margin-left:6px;padding:0;border:0;background:none;cursor:pointer;
    font-family:var(--mono);font-size:10px;color:var(--ink3);text-decoration:underline;
    text-underline-offset:2px;
  }
  .kv dd.pdesc .dmore:hover{color:var(--ink)}
  .rel{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:1px}
  .rel li{
    display:flex;align-items:baseline;gap:8px;padding:6px 6px;cursor:pointer;
    font-size:12px;color:var(--ink2);border:1px solid transparent;
    transition:background-color .16s var(--ease),color .16s var(--ease);
  }
  .rel li:hover{background:var(--hover);color:var(--ink)}
  .rel .rl{font-family:var(--mono);font-size:9.5px;flex:none}
  .rel .rt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
  .note{font-size:11.5px;line-height:1.7;color:var(--ink3);margin-top:6px}

  /* ── 图例与提示 ───────────────────────────────────────────── */
  .legend{
    position:absolute;left:14px;bottom:12px;z-index:4;pointer-events:none;
    display:flex;flex-direction:column;gap:4px;
    font-family:var(--mono);font-size:10px;color:var(--ink3);
  }
  .legend .row{display:flex;align-items:center;gap:7px}
  .legend .dot{width:7px;height:7px;border-radius:50%;flex:none}
  .legend .ring{width:7px;height:7px;border-radius:50%;flex:none;border:1px dashed}
  .legend .bar2{width:14px;height:1px;flex:none}
  .tip{
    position:absolute;left:50%;bottom:12px;transform:translateX(-50%);z-index:4;
    font-family:var(--mono);font-size:10px;color:var(--ink3);white-space:nowrap;
    pointer-events:none;
  }
  .tip kbd{font:inherit;border:1px solid var(--line2);padding:0 4px;color:var(--ink2)}
</style></head>
<body>
<canvas id="cv"></canvas>

<div class="bar">
  <div class="seg" id="seg">
    <button data-m="2d" class="on">2D 力导向</button>
    <button data-m="3d">3D 星图</button>
  </div>
  <div class="grow"></div>
  <div class="stat" id="stat"></div>
  <button class="btn" id="reset">复位 ↺</button>
</div>

<aside id="panel">
  <div class="ph"><h2 id="pt">—</h2><button class="x" id="pc">×</button></div>
  <div class="tags" id="pg"></div>
  <div class="sec">元信息</div>
  <dl class="kv" id="pk"></dl>
  <div class="sec" id="psec">关联</div>
  <ul class="rel" id="pl"></ul>
  <div class="note" id="pnote"></div>
</aside>

<div class="legend" id="legend"></div>
<div class="tip" id="tip"></div>

<script>
(function () {
"use strict";

/* ════════════════════════════════════════════════════════════════
   一、数据：说法 / 关系 / 簇（簇 = 一份资料，由 Python 定好）
   ════════════════════════════════════════════════════════════════ */
const D = __DATA__;
const TAU = Math.PI * 2;
const PANEL = __PANEL__;

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;

function hexRgb(hex) {
  const h = hex.replace("#", "");
  const n = parseInt(h.length === 3 ? h.split("").map(c => c + c).join("") : h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
function rgba(rgb, a) {
  return "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + clamp(a, 0, 1) + ")";
}
function hexRgba(hex, a) { return rgba(hexRgb(hex), a); }
function shade(hex, amt) {
  const c = hexRgb(hex).map(v => clamp(Math.round(v * (1 + amt)), 0, 255));
  return "rgb(" + c[0] + "," + c[1] + "," + c[2] + ")";
}

/* 分类与关系的名字、颜色都从 Python 来：实体有九种类型，写死三种颜色等于把
   "其他"全画成一个样。P 里只留结构性颜色（背景、墨色、焦点色、线色）。 */
const KINDS = new Map((D.kinds || []).map(k => [k.k, k]));
const RELS = new Map((D.rels || []).map(r => [r.k, r]));
const FALLBACK_KIND = { paper: "#7A7466", space: "#9AA6B8" };
const FALLBACK_REL = { paper: "#6B6459", space: "#8FA8C8" };
function kindColor(k) {
  const o = KINDS.get(k);
  return o ? (mode === "3d" ? o.space : o.paper) : FALLBACK_KIND[mode === "3d" ? "space" : "paper"];
}
function kindName(k) { const o = KINDS.get(k); return o ? o.name : k; }
function relColor(r) {
  const o = RELS.get(r);
  return o ? (mode === "3d" ? o.space : o.paper) : FALLBACK_REL[mode === "3d" ? "space" : "paper"];
}
function relName(r) { const o = RELS.get(r); return o ? o.name : r; }

/* 两套调色板。纸面压饱和、靠明度与描边区分；深空必须自发光，否则整片糊掉。
   只提亮不改色相——两套主题读起来是同一张图，不是两张。 */
const THEMES = {
  paper: {
    bg: ["#F6F0E2", "#E4DCC8"], ink: "#17140D", ink2: "#4F4835", ink3: "#6F6857",
    line: [23, 20, 13], focus: "#9E2B1B", plate: "rgba(247,242,230,.92)",
    star: false, grid: true
  },
  space: {
    bg: ["#04070F", "#010206"], ink: "#E9EFFA", ink2: "#93A0B5", ink3: "#8B99AE",
    line: [126, 168, 236], focus: "#C4F566", plate: "rgba(4,8,17,.86)",
    star: true, grid: false
  }
};

const nodes = D.nodes.map(n => ({
  id: n.id, x: n.x, y: n.y, ax: n.x, ay: n.y, vx: 0, vy: 0,
  x0: n.x, y0: n.y,            /* 初始位置：拖乱了以后"复位"要能回到这一版 */
  t: n.t, l: n.l, k: n.k, s: n.s, sn: n.sn, d: n.d,
  hollow: !!n.hollow, desc: n.desc || "", al: n.al || "", m: n.m || 1,
  ext: n.ext || {},
  hit: !!n.hit, fixed: false,
  X: 0, Y: 0, Z: 0, hub: false
}));
const byId = new Map(nodes.map(n => [n.id, n]));
const edges = D.edges
  .map((e, i) => {
    const s = byId.get(e.a), t = byId.get(e.b);
    return s && t ? { idx: i, s, t, w: e.w, r: e.r, o: e.o, n: e.n } : null;
  })
  .filter(Boolean);

/* 簇：成员按度数排，主星压簇心，连线呈放射状 */
const clusters = D.clusters.map(c => {
  const members = nodes.filter(n => n.s === c.id);
  const sorted = members.slice().sort((a, b) => b.d - a.d || a.id.localeCompare(b.id));
  if (sorted.length) sorted[0].hub = true;
  return { id: c.id, name: c.name, members, hub: sorted[0] || null };
}).filter(c => c.members.length);
/* 簇名回填给节点：面板要显示"这颗属于哪一簇"，不想让它在打开时自己再查一遍 */
nodes.forEach(n => {
  const c = clusters.filter(x => x.id === n.s)[0];
  n.sn = c ? c.name : (n.s || "未分簇");
});

// 只画模型判定的关系：同源边在簇里是两两相连，33 个点能织出 135 条蛛网，
// 而"它们同源"这件事已经由虚线椭圆说清楚了。
const drawEdges = edges.filter(e => e.o === "model");

/* ════════════════════════════════════════════════════════════════
   二、状态与视图
   ════════════════════════════════════════════════════════════════ */
const cv = document.getElementById("cv");
const ctx = cv.getContext("2d");
const panelEl = document.getElementById("panel");

let W = 0, H = 0, DPR = 1, NOW = 0;
let mode = "2d";
let P = THEMES.paper;
let cxNow = 0;                        /* 视觉中心：面板展开时是"剩下那块"的一半 */
let sel = null, hov = null;
/* mark = Python 那边"清单里当前这条"，只画一圈细环；sel = 在画布上真点了的那颗。
   两者分开是因为：页面一进来就带着选中项，如果它同时触发压暗，
   整张图会一开机就只剩一颗亮球——那是"搜索命中"的语义，不是"默认状态"。 */
let mark = null;
const matched = new Set(nodes.filter(n => n.hit).map(n => n.id));

/* 视图：world → screen 只走这一层。物理仍在世界坐标里跑，命中测试反算一次。 */
const view = { k: 1, x: 0, y: 0, tk: 1, tx: 0, ty: 0 };
const sim = { alpha: 1, decay: 0.945, min: 0.004 };
const cam = { yaw: 0.6, pitch: -0.34, dist: 1, target: 1, spin: true };
const neb = { clusters: [], k: 1, radius: 1 };

function panelOpen() { return panelEl.classList.contains("open"); }
function availW() { return panelOpen() ? Math.max(300, W - PANEL) : W; }
function centerTarget() { return availW() / 2; }
const CY = () => H / 2 + 8;            /* 视觉中心比几何中心低一点：顶栏压着 58px */

function w2s(x, y) { return { x: (x - view.x) * view.k + cxNow, y: (y - view.y) * view.k + CY() }; }
function s2w(sx, sy) { return { x: (sx - cxNow) / view.k + view.x, y: (sy - CY()) / view.k + view.y }; }

/* ════════════════════════════════════════════════════════════════
   三、2D 力导向
   ════════════════════════════════════════════════════════════════ */
const F = {
  REPULSION: 2100, LINK: 104, STRENGTH: 0.05, ANCHOR: 0.085,
  DAMPING: 0.86, MAXV: 9
};

function bbox2() {
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  nodes.forEach(n => {
    minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
    minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
  });
  return { minX, maxX, minY, maxY };
}

/* 簇级分离：`gs.layout()` 按网格分簇，环半径会把格子塞得只剩几个像素，
   两簇的虚线椭圆就此叠在一起——节点不重叠，但"哪几条是一份资料"的边界被糊掉了。
   这里在力收敛之后做一次簇与簇的矩形分离（沿穿透浅的那根轴推开），
   只搬整簇、不改簇内相对位置，几何上保证留白，比调弹簧参数稳得多。 */
function clusterBox(members) {
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  members.forEach(n => {
    minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
    minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
  });
  return { minX, maxX, minY, maxY };
}

function separateClusters(pad) {
  if (clusters.length < 2) return;
  const items = clusters.map(c => ({ c, box: clusterBox(c.members) }));
  for (let iter = 0; iter < 80; iter++) {
    let moved = false;
    for (let i = 0; i < items.length; i++) {
      for (let j = i + 1; j < items.length; j++) {
        const A = items[i].box, B = items[j].box;
        const ox = Math.min(A.maxX, B.maxX) - Math.max(A.minX, B.minX) + pad * 2;
        const oy = Math.min(A.maxY, B.maxY) - Math.max(A.minY, B.minY) + pad * 2;
        if (ox <= 0 || oy <= 0) continue;
        moved = true;
        const acx = (A.minX + A.maxX) / 2, bcx = (B.minX + B.maxX) / 2;
        const acy = (A.minY + A.maxY) / 2, bcy = (B.minY + B.maxY) / 2;
        if (ox < oy) {
          const s = (ox / 2) * (acx <= bcx ? -1 : 1);
          shift(items[i], s, 0); shift(items[j], -s, 0);
        } else {
          const s = (oy / 2) * (acy <= bcy ? -1 : 1);
          shift(items[i], 0, s); shift(items[j], 0, -s);
        }
      }
    }
    if (!moved) break;
  }
}
function shift(item, dx, dy) {
  item.c.members.forEach(n => { n.x += dx; n.y += dy; n.ax += dx; n.ay += dy; });
  item.box = { minX: item.box.minX + dx, maxX: item.box.maxX + dx,
               minY: item.box.minY + dy, maxY: item.box.maxY + dy };
}

function fit2(animate) {  if (!nodes.length) return;
  const b = bbox2();
  const spanX = Math.max(1, b.maxX - b.minX);
  const spanY = Math.max(1, b.maxY - b.minY);
  /* 留白上下不对称：顶部是 58px 顶栏，底部要放图例与提示。
     对称 padding 会把可用高度白扔掉一百多像素，整张图缩成中间一小团。 */
  const padX = 96, padT = 96, padB = 78;
  const k = clamp(Math.min((availW() - padX * 2) / spanX, (H - padT - padB) / spanY), 0.34, 2.4);
  view.tk = k;
  view.tx = (b.minX + b.maxX) / 2;
  view.ty = (b.minY + b.maxY) / 2;
  if (!animate) { view.k = k; view.x = view.tx; view.y = view.ty; }
}

function step2() {
  if (sim.alpha <= sim.min) return;
  const a = sim.alpha;

  /* 斥力：全对。60 个点是 1770 对，O(N²) 完全够用，不用空间索引。 */
  for (let i = 0; i < nodes.length; i++) {
    const p = nodes[i];
    for (let j = i + 1; j < nodes.length; j++) {
      const q = nodes[j];
      let dx = p.x - q.x, dy = p.y - q.y;
      let d2 = dx * dx + dy * dy;
      if (d2 < 1) { d2 = 1; dx = (Math.random() - 0.5) * 2; dy = (Math.random() - 0.5) * 2; }
      if (d2 > 90000) continue;
      /* alpha 乘在力的外面：放进分母会让 a 越小斥力越大，松手后的弹动全从这儿来 */
      const f = (F.REPULSION / (d2 + 40)) * a;
      const d = Math.sqrt(d2), ux = dx / d, uy = dy / d;
      p.vx += ux * f; p.vy += uy * f;
      q.vx -= ux * f; q.vy -= uy * f;
    }
  }
  /* 弹簧：边越重拉得越紧 */
  drawEdges.forEach(e => {
    const dx = e.t.x - e.s.x, dy = e.t.y - e.s.y;
    const d = Math.hypot(dx, dy) || 1;
    const target = F.LINK * (1.2 - Math.min(0.4, e.w * 0.32));
    const f = (d - target) * F.STRENGTH * (0.6 + e.w) * a;
    const ux = dx / d, uy = dy / d;
    e.s.vx += ux * f; e.s.vy += uy * f;
    e.t.vx -= ux * f; e.t.vy -= uy * f;
  });
  /* 锚点：把每个点拎在自己的初始位置上——初始位置已经是"按资料分好簇"的那版，
     这里只让它松一松，不许它自己重新分组。 */
  nodes.forEach(n => {
    n.vx += (n.ax - n.x) * F.ANCHOR * a;
    n.vy += (n.ay - n.y) * F.ANCHOR * a;
  });
  nodes.forEach(n => {
    if (n.fixed) { n.vx = n.vy = 0; return; }
    n.vx = clamp(n.vx, -F.MAXV, F.MAXV);
    n.vy = clamp(n.vy, -F.MAXV, F.MAXV);
    n.vx *= F.DAMPING; n.vy *= F.DAMPING;
    n.x += n.vx; n.y += n.vy;
  });
  sim.alpha *= sim.decay;
}

/* ════════════════════════════════════════════════════════════════
   四、3D 星图布局
   ════════════════════════════════════════════════════════════════ */
function layout3D() {
  neb.clusters = [];
  if (!clusters.length) return;

  /* 先算各簇体半径，再反推环半径：「簇隔多远」取决于「簇本身多大」，
     这两件事写死在一起，成员数一换就会重叠或者散架。 */
  const groups = clusters.map(c => {
    const members = c.members.slice().sort((a, b) => b.d - a.d || a.id.localeCompare(b.id));
    return { id: c.id, name: c.name, members, R: 34 + Math.sqrt(members.length) * 11.5 };
  });
  const total = groups.length;

  /* 环半径：相邻两簇之间至少空出一个簇宽的 2 倍，星云辉光才不会连成一片 */
  const gap = 2.0;
  let rad = 0;
  for (let i = 0; i < total; i++) {
    const a = groups[i], b = groups[(i + 1) % total];
    const chord = (a.R + b.R) * gap;
    rad = Math.max(rad, chord / (2 * Math.sin(Math.PI / total)));
  }
  rad = total === 1 ? 0 : Math.max(360, rad);

  groups.forEach((g, idx) => {
    /* 簇心铺在 XZ 盘面上，不是 XY 竖平面：相机绕 Y 轴转一圈，
       竖着排的环会在转过 90° 时缩成一根竖线，整张图忽宽忽窄。 */
    const ang = (idx / total) * TAU - Math.PI / 2;
    const cx = Math.cos(ang) * rad, cz = Math.sin(ang) * rad;
    const cy = (Math.sin(idx * 2.399) - 0.5) * g.R * 1.05;
    g.members.forEach((n, i) => {
      if (i === 0) {
        n.X = cx; n.Y = cy; n.Z = cz;              /* 主星压簇心，连线呈放射状 */
      } else {
        /* 成员沿球面均布（黄金角）：沿平面螺旋撒，转到侧面就压成一条线，整簇消失 */
        const u = i / g.members.length;
        const yy = 1 - 2 * u;
        const rr = Math.sqrt(Math.max(0, 1 - yy * yy));
        const th = i * 2.399963 + idx;
        n.X = cx + Math.cos(th) * rr * g.R * 0.74;
        n.Z = cz + Math.sin(th) * rr * g.R * 0.74;
        n.Y = cy + yy * g.R * 0.62;
      }
      n.hub = i === 0;
    });
    neb.clusters.push({ id: g.id, name: g.name, members: g.members, hub: g.members[0],
                        cx, cy, cz, R: g.R });
  });

  /* 黄金角分布自带偏移，5 个簇常挤在画面一角。把整体质心挪回原点，构图才稳。 */
  let mx = 0, my = 0, mz = 0;
  neb.clusters.forEach(c => { mx += c.cx; my += c.cy; mz += c.cz; });
  mx /= neb.clusters.length; my /= neb.clusters.length; mz /= neb.clusters.length;
  nodes.forEach(n => { n.X -= mx; n.Y -= my; n.Z -= mz; });
  neb.clusters.forEach(c => { c.cx -= mx; c.cy -= my; c.cz -= mz; });
  fit3D();
}

/* 整体缩放：按「最远簇心 + 半个簇体」→ 视口宽度反推。
   写死放大系数时，换分辨率或节点数就会缩成一小块或者顶出画面。 */
function fit3D() {
  let rad = 1, rmax = 0;
  nodes.forEach(n => { rad = Math.max(rad, Math.hypot(n.X, n.Z)); });
  neb.clusters.forEach(c => { rmax = Math.max(rmax, c.R * 0.74); });
  neb.radius = rad;
  /* 占屏 50% 是「簇铺满画幅、边缘仍留得下标签」的折中；分母取最远簇心 + 半簇，
     不用最远节点——最远节点会被球壳半径虚抬，把整张图压小一圈。 */
  neb.k = (availW() * 0.5) / (rad * 0.94 + rmax * 0.6);
}

function project3(n) {
  const cy = Math.cos(cam.yaw), sy = Math.sin(cam.yaw);
  const cp = Math.cos(cam.pitch), sp = Math.sin(cam.pitch);
  const x1 = n.X * cy - n.Z * sy;
  const z1 = n.X * sy + n.Z * cy;
  const y1 = n.Y * cp - z1 * sp;
  const z2 = n.Y * sp + z1 * cp;
  /* 透视只留一点点：深度感交给深度雾和星点大小，硬拉透视会让整张图一直"呼吸" */
  const pf = 1 / (1 + z2 * 0.00048 * cam.dist);
  const s = neb.k * pf * cam.dist;
  return { x: cxNow + x1 * s, y: CY() + y1 * s, s, depth: z2 };
}

/* ════════════════════════════════════════════════════════════════
   五、焦点与压暗
   ════════════════════════════════════════════════════════════════ */
function focusId() { return sel || hov; }
function neighboursOf(id) {
  const out = new Set([id]);
  edges.forEach(e => {
    if (e.s.id === id) out.add(e.t.id);
    if (e.t.id === id) out.add(e.s.id);
  });
  return out;
}
let nbCache = { id: null, set: new Set() };
function nb(id) {
  if (nbCache.id !== id) nbCache = { id, set: neighboursOf(id) };
  return nbCache.set;
}
function dimmed(n) {
  if (matched.size) return !matched.has(n.id) && n.id !== sel && n.id !== hov;
  if (!sel) return false;
  return !nb(sel).has(n.id);
}
function isFocusEdge(e) {
  const f = focusId();
  return !!f && (e.s.id === f || e.t.id === f);
}

/* ════════════════════════════════════════════════════════════════
   六、绘制：2D
   ════════════════════════════════════════════════════════════════ */
const labels = [];
function radiusOf(n) {
  return clamp(4.6 + Math.sqrt(n.d) * 1.7 + (n.hub ? 2.6 : 0), 4.6, 14) * clamp(view.k, 0.75, 1.4);
}

function draw2D() {
  /* 簇：虚线椭圆 + 角标。椭圆画在包围盒上而不是质心上，两者差一个偏移量时
     椭圆会整体偏出簇外，看起来就是两个圈穿插。
     只有一条说法也算一簇（比如"未挂来源"）：给它一个小圈，
     否则那颗点孤零零挂在图上，没人知道它属于哪里。 */
  clusters.forEach(c => {
    const pts = c.members.map(n => w2s(n.x, n.y));
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    pts.forEach(p => {
      minX = Math.min(minX, p.x); maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y); maxY = Math.max(maxY, p.y);
    });
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    const single = c.members.length === 1;
    const rx = Math.max(single ? 26 : 46, (maxX - minX) / 2 + 40);
    const ry = Math.max(single ? 26 : 38, (maxY - minY) / 2 + 34);
    ctx.save();
    ctx.setLineDash([5, 8]);
    ctx.beginPath();
    ctx.ellipse(cx, cy, rx, ry, 0, 0, TAU);
    ctx.fillStyle = rgba(P.line, 0.026);
    ctx.strokeStyle = rgba(P.line, 0.24);
    ctx.lineWidth = 1;
    ctx.fill(); ctx.stroke();
    ctx.restore();

    ctx.font = '10px "Cascadia Mono",Consolas,monospace';
    ctx.fillStyle = rgba(P.line, 0.5);
    const name = c.name.length > 22 ? c.name.slice(0, 22) + "…" : c.name;
    /* 顶到画布上沿的簇名会被顶栏压住：压到 68px 以下 */
    ctx.fillText(name, cx - rx + 2, Math.max(68, cy - ry - 7));
  });

  /* 边：弯曲一点点，否则两点之间多条边重合；选中/悬停时跑粒子 */
  drawEdges.forEach(e => {
    const a = w2s(e.s.x, e.s.y), b = w2s(e.t.x, e.t.y);
    const focus = isFocusEdge(e);
    const dim = dimmed(e.s) && dimmed(e.t);
    const dx = b.x - a.x, dy = b.y - a.y;
    const d = Math.hypot(dx, dy) || 1;
    const bend = (e.idx % 2 ? 1 : -1) * 0.05;
    const mx = (a.x + b.x) / 2 - dy * bend;
    const my = (a.y + b.y) / 2 + dx * bend;

    let op = focus ? 0.85 : 0.26 + e.w * 0.3;
    if (dim) op *= 0.2;
    const wid = focus ? 1.6 : 0.8 + e.w * 1.6;

    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.quadraticCurveTo(mx, my, b.x, b.y);
    ctx.strokeStyle = focus ? hexRgba(P.focus, op) : hexRgba(relColor(e.r), op);
    ctx.lineWidth = wid;
    ctx.lineCap = "round";
    ctx.stroke();

    if (focus) {
      const count = e.r === "conflicts" ? 3 : 2;
      for (let i = 0; i < count; i++) {
        const t = (((NOW * 0.00028 + i / count) % 1) + 1) % 1;
        const om = 1 - t;
        const px = om * om * a.x + 2 * om * t * mx + t * t * b.x;
        const py = om * om * a.y + 2 * om * t * my + t * t * b.y;
        ctx.beginPath();
        ctx.arc(px, py, 1.4, 0, TAU);
        ctx.fillStyle = hexRgba(P.focus, 0.8);
        ctx.fill();
      }
    }
  });

  /* 标签的占位：圆点先占，标签再占。允许压过圆点试过一次——三十几个中文长句
     互相叠成一片，比不写字更难读。所以这里只做减法：给最重要的几条腾位置，
     剩下的交给右侧面板与下面的文字清单。 */
  const labelBoxes = nodes.map(n => {
    const p = w2s(n.x, n.y), r = radiusOf(n);
    return { x: p.x - r, y: p.y - r, w: r * 2, h: r * 2 };
  });

  const ordered = nodes.slice().sort((a, b) => rank(a) - rank(b));
  ordered.forEach(n => {
    const p = w2s(n.x, n.y);
    const r = radiusOf(n);
    const color = kindColor(n.k);
    const isSel = n.id === sel, isHov = n.id === hov;
    const dim = dimmed(n) && !isSel && !isHov;
    const pulse = 0.5 + Math.sin(NOW * 0.0024 + n.d) * 0.5;

    ctx.save();
    ctx.globalAlpha = dim ? 0.24 : 1;

    /* 光晕：主星呼吸，选中的给一圈实线 */
    const halo = isSel ? 10 : isHov ? 7 : n.hub ? 2.4 + pulse * 2.2 : 0;
    if (halo > 0) {
      const g = ctx.createRadialGradient(p.x, p.y, r * 0.6, p.x, p.y, r + halo);
      g.addColorStop(0, hexRgba(color, isSel ? 0.34 : 0.2));
      g.addColorStop(1, hexRgba(color, 0));
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(p.x, p.y, r + halo, 0, TAU); ctx.fill();
    }

    const hollow = n.hollow;
    ctx.beginPath(); ctx.arc(p.x, p.y, r, 0, TAU);
    /* 缺资料画成"淡色实心 + 实线红圈 + 虚线圈"：纸面上只描一道红边，
       缩到 60% 就看不出来了；给它一点底色，"这里是个窟窿"才立得住。 */
    ctx.fillStyle = hollow ? hexRgba(color, 0.1) : shade(color, -0.02);
    ctx.fill();
    /* 纸色描边：密集处相邻的点才不会糊成一个黑块，这圈边正好充当印刷压印的留白 */
    ctx.strokeStyle = hollow ? hexRgba(color, 0.95) : P.bg[0];
    ctx.lineWidth = hollow ? 1.6 : 2;
    ctx.stroke();

    if (hollow) {
      ctx.beginPath(); ctx.arc(p.x, p.y, r + 4, 0, TAU);
      ctx.setLineDash([2, 3]); ctx.strokeStyle = hexRgba(color, 0.8);
      ctx.lineWidth = 1.1; ctx.stroke(); ctx.setLineDash([]);
    }
    if (isSel) {
      ctx.beginPath(); ctx.arc(p.x, p.y, r + halo + 5, 0, TAU);
      ctx.strokeStyle = hexRgba(P.focus, 0.8);
      ctx.lineWidth = 1.3;
      ctx.stroke();
    } else if (n.id === mark) {
      /* 清单里"当前这条"：一圈细环。只标位置，不压暗别人。 */
      ctx.beginPath(); ctx.arc(p.x, p.y, r + 6, 0, TAU);
      ctx.strokeStyle = hexRgba(P.focus, 0.55);
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    if (n.hit && !isSel) {
      ctx.beginPath(); ctx.arc(p.x, p.y, r + 4.5, 0, TAU);
      ctx.strokeStyle = rgba(P.line, 0.7);
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    ctx.restore();

    if (!dim && (isSel || isHov || n.hub || n.id === mark || n.d >= 2) && view.k > 0.6) {
      labels.push({ n, p, r, isSel, isHov });
    }
  });

  /* 标签：贪心避让，先放重要的。单侧排会把字都挤到右边，读起来像一列竖排，
     所以先试右侧、再试左侧；靠边（或面板）的候选直接筛掉。 */
  labels.sort((a, b) => scoreLabel(b) - scoreLabel(a));
  ctx.save();
  ctx.textBaseline = "middle";
  const xMax = (panelOpen() ? W - PANEL : W) - 8, xMin = 8;
  labels.forEach(item => {
    const n = item.n, p = item.p, r = item.r;
    const size = clamp(11.5 * clamp(view.k, 0.9, 1.35), 11, 15);
    ctx.font = (item.isSel || item.isHov ? "600 " : "400 ") + size.toFixed(1) + 'px "Microsoft YaHei","PingFang SC",sans-serif';
    /* 一律截到 10 个字：中文说法动辄二十字，放全了只能排下两三条，
       全篇的字就只剩两条能读——短标签加右侧面板，比两条长标签有用。 */
    const cap = 10;
    const txt = n.l.length > cap ? n.l.slice(0, cap) + "…" : n.l;
    const tw = ctx.measureText(txt).width;
    const gap = r + 7;
    /* 先右、再左、再上、再下：单侧排会把字都挤到一边，而上下两格常常是空的 */
    const cands = [
      [p.x + gap, p.y],
      [p.x - gap - tw, p.y],
      [p.x - tw / 2, p.y - gap - size * 0.15],
      [p.x - tw / 2, p.y + gap + size * 0.15]
    ];
    let x = null, y = null, box = null;
    for (const c of cands) {
      if (c[0] < xMin || c[0] + tw > xMax) continue;
      if (c[1] < 64 || c[1] > H - 10) continue;
      const b = { x: c[0] - 2, y: c[1] - size * 0.82, w: tw + 4, h: size * 1.64 };
      if (!hitAny(b, labelBoxes)) { x = c[0]; y = c[1]; box = b; break; }
    }
    if (x === null) {
      if (!(item.isSel || item.isHov)) return;
      x = clamp(p.x + gap, xMin, Math.max(xMin, xMax - tw));
      y = p.y;
      box = { x: x - 2, y: y - size * 0.82, w: tw + 4, h: size * 1.64 };
    }
    labelBoxes.push(box);
    ctx.globalAlpha = item.isSel || item.isHov ? 1 : 0.8;
    /* 描边先走一遍：标签压在自己的光晕、别人的圆点、虚线上都还读得出来 */
    ctx.lineWidth = 3.2;
    ctx.strokeStyle = P.star ? "rgba(4,8,17,.92)" : "rgba(247,242,230,.94)";
    ctx.strokeText(txt, x, y);
    ctx.fillStyle = item.isSel || item.isHov ? P.ink : rgba(P.line, 0.78);
    ctx.fillText(txt, x, y);
  });
  ctx.restore();
  labels.length = 0;
}
function rank(n) {
  return (n.id === sel ? 2 : n.id === hov ? 1 : 0);
}
function scoreLabel(item) {
  return (item.isSel ? 9 : 0) + (item.isHov ? 5 : 0) + item.n.d;
}
function hitAny(box, list) {
  for (let i = 0; i < list.length; i++) {
    const o = list[i];
    if (box.x < o.x + o.w && box.x + box.w > o.x && box.y < o.y + o.h && box.y + box.h > o.y) return true;
  }
  return false;
}

/* ════════════════════════════════════════════════════════════════
   七、绘制：3D
   ════════════════════════════════════════════════════════════════ */
const sprites = new Map();
function sprite(hex) {
  if (sprites.has(hex)) return sprites.get(hex);
  const S = 64, c = document.createElement("canvas");
  c.width = c.height = S;
  const g = c.getContext("2d");
  const grd = g.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
  grd.addColorStop(0, "rgba(255,255,255,.78)");
  grd.addColorStop(0.16, hexRgba(hex, 0.66));
  grd.addColorStop(0.42, hexRgba(hex, 0.26));
  grd.addColorStop(0.72, hexRgba(hex, 0.07));
  grd.addColorStop(1, hexRgba(hex, 0));
  g.fillStyle = grd; g.fillRect(0, 0, S, S);
  sprites.set(hex, c);
  return c;
}
/* 星云要用"没有中心、只有弥散"的柔光：节点 sprite 中心是白的，放大就成了一块白斑 */
const softs = new Map();
function softSprite(hex) {
  if (softs.has(hex)) return softs.get(hex);
  const S = 128, c = document.createElement("canvas");
  c.width = c.height = S;
  const g = c.getContext("2d");
  const grd = g.createRadialGradient(S / 2, S / 2, 0, S / 2, S / 2, S / 2);
  grd.addColorStop(0, hexRgba(hex, 0.46));
  grd.addColorStop(0.32, hexRgba(hex, 0.2));
  grd.addColorStop(0.64, hexRgba(hex, 0.06));
  grd.addColorStop(1, hexRgba(hex, 0));
  g.fillStyle = grd; g.fillRect(0, 0, S, S);
  softs.set(hex, c);
  return c;
}

function draw3D() {
  const proj = nodes.map(n => ({ n, p: project3(n) }));
  let dmin = Infinity, dmax = -Infinity;
  proj.forEach(o => { dmin = Math.min(dmin, o.p.depth); dmax = Math.max(dmax, o.p.depth); });
  const nearOf = d => (dmax - dmin < 1e-3 ? 1 : clamp(1 - (d - dmin) / (dmax - dmin), 0, 1));
  const pts = proj.slice().sort((a, b) => b.p.depth - a.p.depth);   /* 远的先画 */
  const zoomK = clamp(cam.dist, 0.75, 1.7);

  /* 0. 星云辉光：每簇背后一层同色系柔光。节点自己的光晕只有十几像素，
        撑不起 3D 体积，远景看上去就只是一堆亮点。 */
  ctx.save();
  ctx.globalCompositeOperation = "lighter";
  neb.clusters.forEach(c => {
    const p = project3(c.hub);
    const color = kindColor(c.hub.k);
    const dim = !!sel && byId.get(sel).s !== c.id;
    const rad = Math.max(60, c.R * p.s * 2.05);
    ctx.globalAlpha = (dim ? 0.09 : 0.28) * clamp(p.s, 0.5, 1.6);
    ctx.drawImage(softSprite(color), p.x - rad, p.y - rad, rad * 2, rad * 2);
  });
  ctx.restore();

  /* 1. 簇内连线：星图的骨架 */
  ctx.save();
  ctx.lineCap = "round";
  drawEdges.forEach(e => {
    const a = project3(e.s), b = project3(e.t);
    if (a.s < 0.18 || b.s < 0.18) return;
    const f = 0.5 + 0.5 * nearOf((a.depth + b.depth) * 0.5);
    const focus = isFocusEdge(e);
    const dim = !!sel && e.s.id !== sel && e.t.id !== sel
      && !nb(sel).has(e.s.id) && !nb(sel).has(e.t.id);
    let al = (0.1 + 0.2 * f) * (dim ? 0.5 : 1);
    if (focus) al = 0.6;
    ctx.strokeStyle = focus
      ? hexRgba(P.focus, al)
      : hexRgba(relColor(e.r), al * 0.9);
    ctx.lineWidth = focus ? 1.5 : 0.6 + 0.5 * f;
    if (focus) { ctx.shadowColor = hexRgba(P.focus, 0.6); ctx.shadowBlur = 6; }
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
    ctx.shadowBlur = 0;
  });
  ctx.restore();

  /* 2. 星点：三层叠加才像发光体——外层柔光晕、中层色斑、内核白点 */
  ctx.save();
  ctx.globalCompositeOperation = "lighter";
  pts.forEach(({ n, p }) => {
    const color = kindColor(n.k);
    const isSel = n.id === sel, isHov = n.id === hov;
    const dim = dimmed(n) && !isSel && !isHov;
    const f = 0.5 + 0.5 * nearOf(p.depth);
    const base = n.hub ? 7.6 : n.d >= 4 ? 5.9 : n.d >= 2 ? 4.9 : 4.0;
    const size = base * p.s * zoomK * 1.05;
    const tw = n.d >= 6 ? 0.86 + Math.sin(NOW * 0.0019 + n.d) * 0.14 : 1;
    const rr = Math.max(1.6, size * 0.52);
    const hollow = n.hollow;

    const halo = size * (isSel ? 3.3 : n.hub ? 2.85 : 2.2);
    ctx.globalAlpha = clamp((hollow ? 0.08 : 0.26 + f * 0.3) * tw * (dim ? 0.42 : 1) * (isSel ? 1.3 : isHov ? 1.18 : 1), 0.02, 1);
    ctx.drawImage(sprite(color), p.x - halo, p.y - halo, halo * 2, halo * 2);

    if (hollow) {
      /* 未确认的说法不发光：深底上一团灰光是错的语义，它就该只是一道环 */
      ctx.globalAlpha = clamp((dim ? 0.2 : 0.34) * (0.7 + f * 0.45), 0.05, 1);
      ctx.strokeStyle = hexRgba(color, 0.6);
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(p.x, p.y, rr * 1.95, 0, TAU); ctx.stroke();
      ctx.globalAlpha = clamp((dim ? 0.34 : 0.58 + f * 0.3), 0.05, 1);
      ctx.strokeStyle = hexRgba(color, 0.96);
      ctx.lineWidth = 1.3;
      ctx.beginPath(); ctx.arc(p.x, p.y, rr * 1.28, 0, TAU); ctx.stroke();
    } else {
      ctx.globalAlpha = clamp((0.44 + f * 0.36) * tw * (dim ? 0.38 : 1), 0.05, 1);
      ctx.beginPath(); ctx.arc(p.x, p.y, Math.max(0.85, rr * 0.4), 0, TAU);
      ctx.fillStyle = "#fff"; ctx.fill();
    }

    /* 十字芒只给主星与聚焦项：全加就是一层白毛，谁也看不清 */
    if (!dim && (n.hub || isSel || isHov)) {
      const L = rr * (isSel ? 3.6 : n.hub ? 3.0 : 2.5);
      ctx.globalAlpha = (isSel ? 0.74 : n.hub ? 0.34 : 0.46) * tw * clamp(f * 0.8 + 0.2, 0.35, 1);
      ctx.strokeStyle = "rgba(255,255,255,.88)";
      ctx.lineWidth = 0.65;
      ctx.beginPath();
      ctx.moveTo(p.x - L, p.y); ctx.lineTo(p.x + L, p.y);
      ctx.moveTo(p.x, p.y - L * 0.8); ctx.lineTo(p.x, p.y + L * 0.8);
      ctx.stroke();
    }
    if (isSel) {
      ctx.globalAlpha = 0.34 + Math.sin(NOW * 0.003) * 0.14;
      ctx.strokeStyle = hexRgba(P.focus, 0.95);
      ctx.lineWidth = 1.1;
      ctx.beginPath(); ctx.arc(p.x, p.y, rr * 2.9, 0, TAU); ctx.stroke();
    } else if (n.id === mark) {
      /* 清单里"当前这条"：不压暗、不发光，只一圈细环 */
      ctx.globalAlpha = 0.4;
      ctx.strokeStyle = hexRgba(P.focus, 0.85);
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(p.x, p.y, rr * 2.4, 0, TAU); ctx.stroke();
    }
  });
  ctx.restore();

  /* 3. 标签：簇名常驻；选中的那颗单独出一行带底板（长句横穿星点，投影压不住） */
  const items = [];
  neb.clusters.forEach(c => {
    items.push({ node: c.hub, text: c.name + " · " + c.members.length, hub: true, r: c.R,
                 strong: !!sel && byId.get(sel).s === c.id });
  });
  const fo = focusId();
  if (fo) {
    const fn = byId.get(fo);
    if (fn && !fn.hub) items.push({ node: fn, text: fn.l, hub: false, strong: true });
  }
  ctx.save();
  ctx.textBaseline = "middle";
  const occ = [];
  const xMax = (panelOpen() ? W - PANEL : W) - 8;
  items.sort((a, b) => (a.strong ? 1 : 0) - (b.strong ? 1 : 0));
  items.forEach(it => {
    const p = project3(it.node);
    if (p.s < 0.2) return;
    const fs = clamp(11.4 * p.s * 1.12, 10, 13.5);
    ctx.font = (it.strong ? "600 " : "500 ") + fs.toFixed(1) + 'px "Microsoft YaHei","PingFang SC",sans-serif';
    const txt = it.text.length > 22 ? it.text.slice(0, 22) + "…" : it.text;
    const tw = ctx.measureText(txt).width;
    const clampX = v => clamp(v, 8, Math.max(8, xMax - tw));
    let x = 0, y = 0, placed = false;
    if (it.hub) {
      /* 簇名优先落在星团下方，像星座图注；被图例或别的标签占了就退到上方 */
      const dx = it.r * p.s * 0.46 + 10;
      const cands = [[p.x - tw / 2, p.y + dx], [p.x - tw / 2, p.y - dx], [p.x + dx * 0.85, p.y]];
      for (const c of cands) {
        const cx = clampX(c[0]), cy = clamp(c[1], 74, H - 24);
        if (!hitAny({ x: cx - 2, y: cy - fs * 0.9, w: tw + 4, h: fs * 1.8 }, occ)
            && !uiHit(cx - 2, cy - fs * 0.9, tw + 4, fs * 1.8)) { x = cx; y = cy; placed = true; break; }
      }
      if (!placed) return;
    } else {
      const gap = fs * 1.9;
      const cands = [[p.x + gap, p.y], [p.x - gap - tw, p.y], [p.x - tw / 2, p.y - fs * 2.2]];
      for (const c of cands) {
        const cx = clampX(c[0]), cy = clamp(c[1], 74, H - 24);
        if (!hitAny({ x: cx - 2, y: cy - fs * 0.9, w: tw + 4, h: fs * 1.8 }, occ)) {
          x = cx; y = cy; placed = true; break;
        }
      }
      if (!placed) return;
    }
    const box = { x: x - 2, y: y - fs * 0.9, w: tw + 4, h: fs * 1.8 };
    if (hitAny(box, occ) && !it.strong) return;
    occ.push(box);

    const faded = !!sel && byId.get(sel).s !== it.node.s;
    const al = (it.strong ? 1 : 0.84) * (faded ? 0.45 : 1);
    if (it.strong) {
      ctx.globalAlpha = al * 0.94;
      ctx.fillStyle = P.plate;
      ctx.beginPath();
      roundRect(x - 8, y - fs * 0.86, tw + 16, fs * 1.74, 3);
      ctx.fill();
      ctx.strokeStyle = hexRgba(P.focus, 0.3);
      ctx.lineWidth = 1;
      ctx.stroke();
    }
    ctx.globalAlpha = al;
    ctx.shadowColor = P.star ? "rgba(2,6,16,.95)" : "rgba(247,242,230,.95)";
    ctx.shadowBlur = 6;
    ctx.fillStyle = it.strong ? P.ink : rgba(P.line, 0.86);
    ctx.fillText(txt, x, y);
    ctx.shadowBlur = 0;
  });
  ctx.restore();
}

function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

/* 左下角图例、底部提示是浮在画布上的 DOM，星图的簇名不认识它们，
   于是"缺资料"这类落在左下角的字会正好糊在图例上。量一次，当禁区躲开。 */
let uiBoxes = [], uiStamp = -1e9;
function measureUi() {
  uiBoxes = [];
  ["legend", "tip"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    const r = el.getBoundingClientRect();
    if (r.width > 2 && r.height > 2) {
      uiBoxes.push({ x: r.left - 6, y: r.top - 4, w: r.width + 12, h: r.height + 8 });
    }
  });
}
function uiHit(x, y, w, h) {
  return hitAny({ x, y, w, h }, uiBoxes);
}

/* ════════════════════════════════════════════════════════════════
   八、背景（两套底，各自离屏缓存一次）
   ════════════════════════════════════════════════════════════════ */
let bgCache = null, bgKey = "";

function seedRnd(seed) {
  let s = seed >>> 0;
  return function () { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
}
function newLayer() {
  const c = document.createElement("canvas");
  c.width = Math.round(W * DPR); c.height = Math.round(H * DPR);
  const g = c.getContext("2d");
  g.scale(DPR, DPR);
  return { c, g };
}
function buildPaper() {
  const { c, g } = newLayer();
  const grd = g.createRadialGradient(W * 0.5, H * 0.4, 0, W * 0.5, H * 0.4, Math.max(W, H) * 0.85);
  grd.addColorStop(0, "#F2ECDE");
  grd.addColorStop(1, P.bg[1]);
  g.fillStyle = grd; g.fillRect(0, 0, W, H);
  /* 点阵：把底色变成"实验纸"而不是一片空白。1px 点、22px 间距。 */
  g.fillStyle = "rgba(23,20,13,.12)";
  for (let y = 22; y < H; y += 22) for (let x = 22; x < W; x += 22) g.fillRect(x, y, 1, 1);
  return c;
}
function buildSpace() {
  const { c, g } = newLayer();
  const cx = W * 0.5, cy = H * 0.44, R = Math.hypot(W, H);

  g.fillStyle = "#010206"; g.fillRect(0, 0, W, H);
  /* 中心透一点蓝、边缘近全黑：纯平黑会让星点像浮在塑料上 */
  const base = g.createRadialGradient(cx, cy, 0, cx, cy, R * 0.58);
  base.addColorStop(0, "#0B1526");
  base.addColorStop(0.38, "#070D19");
  base.addColorStop(0.7, "#04070F");
  base.addColorStop(1, "#010205");
  g.fillStyle = base; g.fillRect(0, 0, W, H);

  /* 星云：三团极淡彩色雾。必须加法叠加 + 多段衰减，单段线性渐变会在边界留硬边 */
  g.globalCompositeOperation = "lighter";
  [[0.18, 0.24, 0.3, "96,132,255", 0.22],
   [0.82, 0.6, 0.34, "150,96,255", 0.16],
   [0.48, 0.9, 0.26, "52,196,178", 0.1]].forEach(b => {
    const bx = b[0] * W, by = b[1] * H, br = b[2] * R;
    const gr = g.createRadialGradient(bx, by, 0, bx, by, br);
    gr.addColorStop(0, "rgba(" + b[3] + "," + b[4] + ")");
    gr.addColorStop(0.32, "rgba(" + b[3] + "," + b[4] * 0.52 + ")");
    gr.addColorStop(0.66, "rgba(" + b[3] + "," + b[4] * 0.17 + ")");
    gr.addColorStop(1, "rgba(" + b[3] + ",0)");
    g.fillStyle = gr; g.fillRect(bx - br, by - br, br * 2, br * 2);
  });
  const cg = g.createRadialGradient(W * 0.5, H * 0.46, 0, W * 0.5, H * 0.46, Math.min(W, H) * 0.66);
  cg.addColorStop(0, "rgba(74,112,204,.07)");
  cg.addColorStop(0.5, "rgba(58,82,160,.05)");
  cg.addColorStop(1, "rgba(40,50,120,0)");
  g.fillStyle = cg; g.fillRect(0, 0, W, H);

  /* 星场：三档亮度按面积铺，4K 下不会变稀，1080p 也不会糊成一片 */
  const rnd = seedRnd(20261111);
  const N = Math.round(W * H / 4800);
  for (let i = 0; i < N; i++) {
    const x = rnd() * W, y = rnd() * H, t = rnd();
    const r = t > 0.988 ? 1.4 : t > 0.94 ? 0.95 : 0.6;
    g.fillStyle = "rgba(190,208,240," + (0.08 + t * t * 0.36).toFixed(3) + ")";
    g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill();
  }
  /* 少数亮星带十字：深空要有几根"针尖"，否则整片读作噪点 */
  for (let i = 0; i < 7; i++) {
    const x = (0.06 + rnd() * 0.88) * W, y = (0.06 + rnd() * 0.88) * H;
    if (Math.abs(x - cx) < W * 0.2 && Math.abs(y - cy) < H * 0.22) continue;
    const s = 0.65 + rnd() * 0.7;
    const gr = g.createRadialGradient(x, y, 0, x, y, s * 7);
    gr.addColorStop(0, "rgba(255,255,255,.4)");
    gr.addColorStop(0.22, "rgba(200,220,255,.12)");
    gr.addColorStop(1, "rgba(180,205,255,0)");
    g.fillStyle = gr; g.beginPath(); g.arc(x, y, s * 7, 0, TAU); g.fill();
    g.strokeStyle = "rgba(215,232,255,.15)"; g.lineWidth = 0.6;
    g.beginPath();
    g.moveTo(x - s * 4.5, y); g.lineTo(x + s * 4.5, y);
    g.moveTo(x, y - s * 4.5); g.lineTo(x, y + s * 4.5);
    g.stroke();
  }
  /* 暗角：把视线压回中心 */
  g.globalCompositeOperation = "source-over";
  const vg = g.createRadialGradient(cx, cy, Math.min(W, H) * 0.3, cx, cy, Math.max(W, H) * 0.78);
  vg.addColorStop(0, "rgba(0,0,0,0)");
  vg.addColorStop(0.58, "rgba(0,0,0,.2)");
  vg.addColorStop(1, "rgba(0,0,0,.62)");
  g.fillStyle = vg; g.fillRect(0, 0, W, H);
  return c;
}
function drawBg() {
  const key = (mode === "3d" ? "space" : "paper") + W + "x" + H;
  if (bgKey !== key) {
    bgKey = key;
    bgCache = mode === "3d" ? buildSpace() : buildPaper();
  }
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.drawImage(bgCache, 0, 0);
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
}

/* ════════════════════════════════════════════════════════════════
   九、面板：点一颗球，右侧出它的档案
   ════════════════════════════════════════════════════════════════ */
const pt = document.getElementById("pt");
const pg = document.getElementById("pg");
const pk = document.getElementById("pk");
const pl = document.getElementById("pl");
const pnote = document.getElementById("pnote");

function openPanel(id) {
  const n = byId.get(id);
  if (!n) return closePanel();
  const wasOpen = panelOpen();
  sel = id;
  const color = kindColor(n.k);
  const kname = kindName(n.k);
  /* 按类型分簇时簇名就是类型名，再挂一个同样的标签只会让人以为是两件事 */
  const sameCluster = (n.sn || "") === kname;
  pt.textContent = n.t;
  pg.innerHTML =
    '<span class="tag"><i style="background:' + color + '"></i>' + kname + "</span>" +
    (sameCluster ? "" : '<span class="tag">' + esc(n.sn || n.s || "未分簇") + "</span>") +
    '<span class="tag">连接 ' + n.d + "</span>" +
    (matched.has(n.id) ? '<span class="tag">命中</span>' : "");
  const cluster = clusters.filter(c => c.id === n.s)[0];
  /* 说明：默认只露一行摘要，长的给一个「展开」——面板不该被一段长说明撑成一面墙 */
  const DESC_CHARS = 46;
  const longDesc = !!(n.desc && n.desc.length > DESC_CHARS);
  const descShort = longDesc ? n.desc.slice(0, DESC_CHARS) + "…" : (n.desc || "");
  pk.innerHTML =
    "<dt>分类</dt><dd>" + esc(kname) + "</dd>" +
    (sameCluster ? "" : "<dt>簇</dt><dd>" + esc(n.sn || "未分簇") + "</dd>") +
    "<dt>提及</dt><dd>" + (n.m || 1) + " 次</dd>" +
    "<dt>关系</dt><dd>" + n.d + " 条</dd>" +
    (n.al ? "<dt>别名</dt><dd>" + esc(n.al) + "</dd>" : "") +
    (cluster && cluster.members.length > 1
      ? "<dt>同簇</dt><dd>" + (cluster.members.length - 1) + " 条</dd>" : "") +
    (n.desc
      ? '<dt>说明</dt><dd class="pdesc"><span id="pdesc-t">' + esc(descShort) + "</span>" +
        (longDesc ? ' <button type="button" class="dmore">展开</button>' : "") + "</dd>"
      : "") +
    Object.keys(n.ext || {}).map(k => "<dt>" + esc(k) + "</dt><dd>" + esc(n.ext[k]) + "</dd>").join("");

  const more = pk.querySelector(".dmore");
  if (more) {
    more.addEventListener("click", ev => {
      ev.stopPropagation();
      const body = document.getElementById("pdesc-t");
      const open = more.dataset.open === "1";
      if (body) body.textContent = open ? descShort : n.desc;
      more.dataset.open = open ? "0" : "1";
      more.textContent = open ? "展开" : "收起";
    });
  }

  /* 关联：冲突排前面——两条说法打了架，比"同一份资料"更该被看见 */
  const list = edges.filter(e => e.s.id === id || e.t.id === id);
  list.sort((a, b) => {
    const ca = a.r === "conflicts" ? 1 : 0, cb = b.r === "conflicts" ? 1 : 0;
    return cb - ca || b.w - a.w;
  });
  document.getElementById("psec").textContent = "关联 · " + list.length;
  pl.innerHTML = list.slice(0, 9).map(e => {
    const other = e.s.id === id ? e.t : e.s;
    const label = relName(e.r);
    const col = relColor(e.r);
    return '<li data-go="' + other.id + '"><span class="rl" style="color:' + col + '">' +
      label + '</span><span class="rt">' + esc(other.l) + "</span></li>";
  }).join("") || '<li style="color:var(--ink3);cursor:default">还没有连到别的说法</li>';
  pnote.textContent = list.length > 9 ? "这里列出 9 条，其余在下面的节点档案与关系清单里。" : "";

  panelEl.classList.add("open");
  /* 只在"面板从关到开"时重排视口：已经开着还每点一颗就重算 k，
     会把用户自己缩放过的那一版顶回去。 */
  if (!wasOpen) fit2(true);
  panelEl.scrollTop = 0;
}

function closePanel() {
  const wasOpen = panelOpen();
  sel = null;
  panelEl.classList.remove("open");
  if (wasOpen) fit2(true);
}
document.getElementById("pc").addEventListener("click", closePanel);
pl.addEventListener("click", e => {
  const li = e.target.closest("li[data-go]");
  if (!li) return;
  const id = li.getAttribute("data-go");
  if (byId.get(id)) {
    openPanel(id);
    if (mode === "3d") { cam.spin = false; }
  }
});
function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

/* ════════════════════════════════════════════════════════════════
   十、顶栏 / 图例 / 提示
   ════════════════════════════════════════════════════════════════ */
function updateStats() {
  const modelEdges = edges.filter(e => e.o === "model").length;
  /* 这里数的是"点"，不是"种说法"：同一句话在两份资料里出现过，图上就是两个点。
     页头那块报的是去重后的种数，两个数字不一样是对的，标签上要区分开。 */
  document.getElementById("stat").innerHTML =
    "节点 <b>" + nodes.length + "</b> · 关系 <b>" + modelEdges + "</b> · 簇 <b>" +
    clusters.length + "</b>";
}

function buildLegend() {
  const rows = (D.kinds || []).map(k => k.k === "other"
    ? '<div class="row"><i class="ring" style="border-color:' + kindColor(k.k) + '"></i>' +
      kindName(k.k) + "</div>"
    : '<div class="row"><i class="dot" style="background:' + kindColor(k.k) + '"></i>' +
      kindName(k.k) + "</div>");
  const relRows = (D.rels || []).slice(0, 4).map(r =>
    '<div class="row"><i class="bar2" style="background:' + relColor(r.k) + '"></i>' +
    relName(r.k) + "</div>");
  const tail = mode === "3d"
    ? '<div class="row" style="color:var(--ink3)">拖拽旋转 · 滚轮拉近 · 双击复位</div>'
    : '<div class="row" style="color:var(--ink3)">虚线椭圆 = 同一个簇</div>';
  document.getElementById("legend").innerHTML = rows.join("") + relRows.join("") + tail;
}

function updateTip() {
  document.getElementById("tip").innerHTML = mode === "2d"
    ? '拖节点拨动布局 · 滚轮缩放 · 双击回到全图 · <kbd>Esc</kbd> 收起面板'
    : '拖动旋转星图 · 滚轮拉近 · 双击复位 · 点一颗星看它连着谁';
}

function applyMode(next) {
  mode = next;
  P = mode === "3d" ? THEMES.space : THEMES.paper;
  document.body.classList.toggle("space", mode === "3d");
  bgKey = "";
  buildLegend();
  updateTip();
  if (mode === "3d") {
    layout3D();
    cam.spin = true;
  } else {
    fit2(true);
  }
  try { sessionStorage.setItem("cf_graph_mode", mode); } catch (e) { /* 私有模式：记不住就算了 */ }
}

document.getElementById("seg").addEventListener("click", e => {
  const b = e.target.closest("button[data-m]");
  if (!b) return;
  const next = b.getAttribute("data-m");
  if (next === mode) return;
  [...e.currentTarget.querySelectorAll("button")].forEach(x => x.classList.toggle("on", x === b));
  closePanel();
  applyMode(next);
});

document.getElementById("reset").addEventListener("click", () => {
  if (mode === "2d") {
    /* 复位 = 回到"分好簇的那一版"，不只是把视口拉回来：
       拖乱了半天以后再点复位，图应该认得出来，而不是一堆停在原地的点。 */
    nodes.forEach(n => {
      n.x = n.x0; n.y = n.y0; n.ax = n.x0; n.ay = n.y0;
      n.vx = n.vy = 0; n.fixed = false;
    });
    sim.alpha = 0.5;
    fit2(true);
  } else {
    cam.target = 1; cam.yaw = 0.6; cam.pitch = -0.34; cam.spin = true;
  }
});

/* ════════════════════════════════════════════════════════════════
   十一、交互
   ════════════════════════════════════════════════════════════════ */
let dragging = false, dragNode = null, panning = false, moved = 0;
let last = { x: 0, y: 0 };
const pend = { x: 0, y: 0 };
const grab = { x: 0, y: 0 };

function flushPend() {
  if (!pend.x && !pend.y) return;
  if (mode === "2d") {
    if (!dragNode) {
      view.x = clamp(view.x - pend.x / view.k, bbox2().minX - 320, bbox2().maxX + 320);
      view.y = clamp(view.y - pend.y / view.k, bbox2().minY - 320, bbox2().maxY + 320);
      view.tx = view.x; view.ty = view.y;
    }
  } else {
    cam.yaw -= pend.x * 0.006;
    cam.pitch = clamp(cam.pitch + pend.y * 0.005, -1.15, 1.15);
  }
  pend.x = 0; pend.y = 0;
}

function pick2D(mx, my) {
  let best = null, bd = 1e9;
  nodes.forEach(n => {
    const p = w2s(n.x, n.y);
    const d = (p.x - mx) ** 2 + (p.y - my) ** 2;
    const tol = radiusOf(n) + 9;
    if (d < tol * tol && d < bd) { bd = d; best = n; }
  });
  return best;
}
function pick3D(mx, my) {
  let best = null, bd = 1e9;
  nodes.forEach(n => {
    const p = project3(n);
    const d = (p.x - mx) ** 2 + (p.y - my) ** 2;
    const tol = Math.max(13, 17 * p.s);
    if (d < tol * tol && d < bd) { bd = d; best = n; }
  });
  return best;
}

cv.addEventListener("pointerdown", e => {
  const r = cv.getBoundingClientRect();
  const mx = e.clientX - r.left, my = e.clientY - r.top;
  cv.setPointerCapture(e.pointerId);
  last = { x: mx, y: my }; moved = 0; pend.x = 0; pend.y = 0;

  const hit = mode === "2d" ? pick2D(mx, my) : pick3D(mx, my);
  hov = hit ? hit.id : null;
  if (hit && mode === "2d") {
    dragNode = hit;
    const w0 = s2w(mx, my);
    grab.x = hit.x - w0.x; grab.y = hit.y - w0.y;
    hit.fixed = true; hit.vx = hit.vy = 0;
    /* 起手先归零：指头还没动，不该有任何力在跑 */
    sim.alpha = 0;
    dragging = true;
  } else if (hit) {
    dragNode = hit;            /* 3D 里"按住一颗星"仍然算转视角，点一下才算选中 */
    dragging = true; cam.spin = false;
  } else {
    panning = true; dragging = true; cam.spin = false;
    sim.alpha = 0;
  }
  cv.classList.add("dragging");
});

cv.addEventListener("pointermove", e => {
  const r = cv.getBoundingClientRect();
  const mx = e.clientX - r.left, my = e.clientY - r.top;
  const dx = mx - last.x, dy = my - last.y;
  moved += Math.abs(dx) + Math.abs(dy);

  if (!dragging) {
    const hit = mode === "2d" ? pick2D(mx, my) : pick3D(mx, my);
    hov = hit ? hit.id : null;
    cv.classList.toggle("pointing", !!hit);
    return;
  }
  if (dragNode && mode === "2d") {
    const w = s2w(mx, my);
    dragNode.x = w.x + grab.x;
    dragNode.y = w.y + grab.y;
    dragNode.vx = dragNode.vy = 0;
    /* 只在"手在动"时给一点点 alpha：连着的点会跟着让位，手一停 alpha 自己衰减到零，
       不会出现"手已经停了、图里的点还在漂"那种余振。 */
    sim.alpha = 0.05;
  } else {
    pend.x += dx; pend.y += dy;
  }
  last = { x: mx, y: my };
});

cv.addEventListener("pointerup", () => {
  const wasNode = dragNode;
  dragging = false; panning = false;
  pend.x = 0; pend.y = 0;
  cv.classList.remove("dragging");
  if (wasNode && mode === "2d") {
    wasNode.fixed = false;
    wasNode.vx = wasNode.vy = 0;
    /* 锚点搬到落点：松手后不再有别的力把它拽回原处 */
    wasNode.ax = wasNode.x; wasNode.ay = wasNode.y;
    sim.alpha = 0;
  }
  if (moved < 6 && wasNode) openPanel(wasNode.id);
  else if (moved < 6 && !wasNode) closePanel();
  dragNode = null;
  setTimeout(() => { cam.spin = true; }, 1800);
});

cv.addEventListener("pointercancel", () => {
  dragging = false; panning = false;
  pend.x = 0; pend.y = 0;
  cv.classList.remove("dragging");
  if (dragNode && mode === "2d") { dragNode.fixed = false; dragNode.vx = dragNode.vy = 0; }
  dragNode = null; moved = 0;
});

cv.addEventListener("dblclick", () => {
  if (mode === "2d") { sim.alpha = 0.4; fit2(true); }
  else { cam.target = 1; cam.yaw = 0.6; cam.pitch = -0.34; }
});

cv.addEventListener("wheel", e => {
  e.preventDefault();
  const r = cv.getBoundingClientRect();
  const mx = e.clientX - r.left, my = e.clientY - r.top;
  if (mode === "2d") {
    const before = s2w(mx, my);
    const k2 = clamp(view.k * Math.exp(-e.deltaY * 0.0016), 0.4, 3.4);
    if (k2 === view.k) return;
    view.k = k2;
    view.x = before.x - (mx - cxNow) / k2;
    view.y = before.y - (my - CY()) / k2;
    view.tk = view.k; view.tx = view.x; view.ty = view.y;
    /* 缩放只改视口，不动力学：滚一下轮子整张图就抖，是上一版的老毛病 */
  } else {
    cam.target = clamp(cam.target * Math.exp(e.deltaY * 0.0012), 0.42, 2.6);
  }
}, { passive: false });

document.addEventListener("keydown", e => {
  if (e.key === "Escape") closePanel();
});

/* ════════════════════════════════════════════════════════════════
   十二、主循环
   ════════════════════════════════════════════════════════════════ */
function frame(t) {
  NOW = t || 0;
  flushPend();

  if (mode === "2d") {
    /* 拖动中只有"抓着一颗球"时才跑力学（其余点让位）；平移时 alpha 本来就是 0 */
    if (sim.alpha > sim.min && (!dragging || dragNode)) step2();
  } else if (cam.spin && !dragging && !sel) {
    /* 选中一颗星时停下自转：字都在动，读不下去 */
    cam.yaw += 0.0011;
  }
  cam.dist = lerp(cam.dist, cam.target, 0.09);

  /* 面板开合会改变可用宽度：中心逐帧逼近目标，不瞬跳也不回弹 */
  cxNow = lerp(cxNow, centerTarget(), 0.16);
  if (!dragging) {
    const dv = Math.abs(view.tk - view.k) + Math.abs(view.tx - view.x) + Math.abs(view.ty - view.y);
    if (dv > 1e-3) {
      view.k = lerp(view.k, view.tk, 0.2);
      view.x = lerp(view.x, view.tx, 0.2);
      view.y = lerp(view.y, view.ty, 0.2);
    } else {
      view.k = view.tk; view.x = view.tx; view.y = view.ty;
    }
  }

  drawBg();
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  if (mode === "2d") draw2D(); else draw3D();

  if (NOW - uiStamp > 400) { uiStamp = NOW; measureUi(); }
  requestAnimationFrame(frame);
}

function resize() {
  DPR = Math.min(window.devicePixelRatio || 1, 2);
  W = cv.clientWidth; H = cv.clientHeight;
  cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  cxNow = centerTarget();
  bgKey = "";
  if (mode === "2d") fit2(false); else fit3D();
}
window.addEventListener("resize", resize);

/* ════════════════════════════════════════════════════════════════
   十三、启动
   ════════════════════════════════════════════════════════════════ */
/* 画布不自动开面板：下面那份文字清单已经有一条"当前"，两个面板同时亮会打架。
   这里只把 Python 传来的选中项记成 mark，画一圈细环；点一下才出档案。 */
const initial = D.nodes.filter(n => n.sel)[0];
if (initial) mark = initial.id;

resize();
/* 先静跑几步把初始布局松开，免得第一帧看到一坨未发酵的点 */
for (let i = 0; i < 70; i++) step2();
separateClusters(46);
nodes.forEach(n => { n.x0 = n.x; n.y0 = n.y; });
sim.alpha = 0.6;
layout3D();

let saved = null;
try { saved = sessionStorage.getItem("cf_graph_mode"); } catch (e) { saved = null; }
if (saved === "3d" || location.hash.indexOf("3d") >= 0) {
  [...document.querySelectorAll("#seg button")].forEach(b =>
    b.classList.toggle("on", b.getAttribute("data-m") === "3d"));
  applyMode("3d");
} else {
  applyMode("2d");
}
updateStats();
requestAnimationFrame(frame);

/* 调试钩子：只有地址带 #debug 才挂到 window，正常打开完全不存在。 */
if (location.hash.indexOf("debug") >= 0) {
  window.__CFG__ = {
    nodes, edges, clusters, view, sim, cam, neb,
    w2s, s2w, project3, openPanel, closePanel, applyMode,
    alpha: () => +sim.alpha.toFixed(6),
    state: () => ({ dragging, moved, drag: dragNode ? dragNode.id : null,
                    sel, hov, mode, k: +view.k.toFixed(3) })
  };
}
}());
</script>
</body></html>
"""
