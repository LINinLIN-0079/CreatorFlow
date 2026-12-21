"""导出：把图谱变成别人能打开、能继续用的文件。

六种格式，各有各的用途，没有一种是"陪衬"：

| 格式 | 谁用 | 为什么是它 |
|---|---|---|
| Markdown | 写报告、交作业 | 人读，带引文核对表 |
| JSON | 二次开发、喂给别的模型 | 结构完整，字段稳定 |
| CSV | Excel 里筛、排序 | 一行一条，实体与关系用"记录类型"区分 |
| Mermaid | 贴进文档 / 语雀 / GitHub | 文本即图，改字就能改图 |
| HTML | 发给别人看 | 单文件、离线可开、能点节点看详情 |
| GraphML | Gephi / yEd / Cytoscape | 图分析工具的标准入口 |

规矩：
1. 导出内容只来自图谱（人采纳过的），**不掺候选里被驳回的东西**。
2. 每次导出都记 `export_record`（含 sha256），事后能确认"发出去的是哪一版"。
3. 文件名带时间戳与序号，不覆盖旧文件——导出是留痕行为，不是"另存为"。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape as xml_escape

from config.settings import Settings
from core.enums import (
    ENTITY_LABEL,
    EXPORT_LABEL,
    EXPORT_SUFFIX,
    RELATION_LABEL,
    ActorType,
    EntityType,
    EventAction,
    ExportFormat,
    TargetType,
)
from core.ids import new_id, utcnow
from core.schemas import ExportRecord, GraphEdge, GraphNode, Message, ReviewEvent
from services import graph_service, redact_service
from services.errors import ServiceError
from storage.repository import Repository

TITLE = "信息图谱"


@dataclass(frozen=True)
class Bundle:
    """一次导出需要的全部材料。先取一次快照，避免导出到一半数据变了。"""

    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]
    messages: tuple[Message, ...]
    generated_at: datetime
    # 图谱名称由用户起（设置里改），导出件的大标题与文件名都跟着它走。
    title: str = TITLE

    # 索引在快照时算一次。以前是 property，每次访问都重建一遍——
    # 在"逐节点取来源消息"的循环里，480 个节点要重建 480 次消息字典。
    node_by_id: dict[str, GraphNode] = field(init=False, repr=False, compare=False)
    message_by_id: dict[str, Message] = field(init=False, repr=False, compare=False)
    type_counts: Counter[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "node_by_id", {node.id: node for node in self.nodes})
        object.__setattr__(
            self, "message_by_id", {message.id: message for message in self.messages}
        )
        object.__setattr__(
            self,
            "type_counts",
            Counter(ENTITY_LABEL[node.etype] for node in self.nodes),
        )


def snapshot(
    repo: Repository, *, version_id: str | None = None, title: str = TITLE
) -> Bundle:
    """取一份导出材料。`version_id` 有值就导那一版快照，否则导当前图谱。"""
    if version_id:
        loaded = repo.load_version(version_id)
        if loaded is None:
            raise ServiceError("这一版快照不见了（可能已被删除）。刷新页面挑一版再导。")
        _, nodes, edges = loaded
        if not nodes:
            raise ServiceError("这一版快照里没有节点，换一版再导。")
        used = {message_id for node in nodes for message_id in node.message_ids}
        messages = [message for message in repo.list_messages() if message.id in used]
        return Bundle(
            nodes=tuple(nodes),
            edges=tuple(edges),
            messages=tuple(messages),
            generated_at=utcnow(),
            title=title,
        )

    view = graph_service.load(repo)
    if view.empty:
        raise ServiceError("图谱还是空的：先去 ③ 信息图谱页点「生成图谱」，把已采纳的条目录进去。")
    messages = repo.list_messages()
    used = {message_id for node in view.nodes for message_id in node.message_ids}
    return Bundle(
        nodes=view.nodes,
        edges=view.edges,
        messages=tuple(message for message in messages if message.id in used),
        generated_at=utcnow(),
        title=title,
    )


def _stamp(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")


def _file_stamp(value: datetime) -> str:
    return value.astimezone().strftime("%Y%m%d-%H%M%S")


def _source_titles(bundle: Bundle, node: GraphNode) -> str:
    by_id = bundle.message_by_id
    titles = [by_id[item].title for item in node.message_ids if item in by_id]
    if not titles:
        return "—"
    head = "、".join(titles[:3])
    return head if len(titles) <= 3 else f"{head} 等 {len(titles)} 条"


def _cell(text: str, limit: int = 80) -> str:
    cleaned = " ".join(str(text or "").split()).replace("|", "／")
    return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}…"


def build_markdown(bundle: Bundle, *, include_full_sources: bool = False) -> str:
    lines: list[str] = [f"# {bundle.title}", ""]
    lines.append(
        f"> 生成时间：{_stamp(bundle.generated_at)}　·　"
        f"{len(bundle.nodes)} 个实体　·　{len(bundle.edges)} 条关系　·　"
        f"来自 {len(bundle.messages)} 条消息"
    )
    lines += ["", "> 本文件只包含**人工采纳**的条目；模型原始输出与被驳回项不在其中。", ""]

    lines += ["## 一、概览", "", "| 实体类型 | 数量 |", "| --- | --- |"]
    for label, count in bundle.type_counts.most_common():
        lines.append(f"| {label} | {count} |")
    lines.append(f"| **合计** | **{len(bundle.nodes)}** |")
    lines.append("")

    lines += ["## 二、实体", ""]
    by_type: dict[str, list[GraphNode]] = {}
    for node in bundle.nodes:
        by_type.setdefault(ENTITY_LABEL[node.etype], []).append(node)
    for label, items in by_type.items():
        lines += [f"### {label}（{len(items)}）", ""]
        lines += ["| 名称 | 说明 | 提及 | 别名 | 来源消息 |", "| --- | --- | --- | --- | --- |"]
        for node in items:
            lines.append(
                f"| **{_cell(node.name, 24)}** | {_cell(node.description, 90)} | "
                f"{node.mention_count} | {_cell('、'.join(node.aliases), 40) or '—'} | "
                f"{_cell(_source_titles(bundle, node), 60)} |"
            )
        lines.append("")

    lines += ["## 三、关系", ""]
    node_by_id = bundle.node_by_id
    if bundle.edges:
        lines += [
            "| 起点 | 关系 | 终点 | 说明 | 置信度 | 支持 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for edge in bundle.edges:
            left = node_by_id.get(edge.from_node)
            right = node_by_id.get(edge.to_node)
            lines.append(
                f"| {_cell(left.name if left else '?', 24)} | "
                f"{RELATION_LABEL[edge.rtype]} | "
                f"{_cell(right.name if right else '?', 24)} | "
                f"{_cell(edge.description, 80)} | {edge.weight:.2f} | {edge.support} |"
            )
    else:
        lines.append("（没有已采纳的关系。实体之间还没有连起来，不影响实体本身可用。）")
    lines.append("")

    lines += ["## 四、实体速查", "", "| 实体 | 类型 | 说明 |", "| --- | --- | --- |"]
    for node in bundle.nodes:
        lines.append(
            f"| {_cell(node.name, 24)} | {ENTITY_LABEL[node.etype]} | {_cell(node.description, 90) or '—'} |"
        )
    lines.append("")

    lines += ["## 五、来源消息", ""]
    for message in bundle.messages:
        when = (
            message.sent_at.astimezone().strftime("%Y-%m-%d %H:%M")
            if message.sent_at
            else "时间未记录"
        )
        sender = f"　·　{message.sender}" if message.sender else ""
        lines += [f"### {message.title}", "", f"> {when}{sender}　·　{message.channel.value}", ""]
        excerpt = " ".join(message.raw_text.split())
        if include_full_sources:
            lines += [excerpt, ""]
        else:
            lines += [excerpt[:300] + ("…" if len(excerpt) > 300 else ""), ""]

    lines += [
        "## 六、说明",
        "",
        "- 实体与关系均由模型从消息中抽取，并经人工逐条采纳后才进入本图谱。",
        "- 「提及」是同一个实体在已采纳条目里出现的次数，不是原文词频。",
        "- 关系方向按原文语义保留；「相关」类关系不区分方向。",
        "",
    ]
    return "\n".join(lines)


def build_json(bundle: Bundle, *, include_full_sources: bool = False) -> str:
    """JSON：默认不写原文全文。

    `include_full_sources` 以前只对 Markdown 生效，JSON 无论开关都带 `raw_text`——
    用户以为导出的是一份"结构"，实际拿到的是全部原始内容。
    """
    messages = [
        {
            "id": message.id,
            "title": message.title,
            "channel": message.channel.value,
            "sender": message.sender,
            "sent_at": message.sent_at.isoformat() if message.sent_at else None,
            **({"raw_text": message.raw_text} if include_full_sources else {}),
        }
        for message in bundle.messages
    ]
    payload = {
        "title": bundle.title,
        "generated_at": bundle.generated_at.isoformat(),
        "counts": {
            "nodes": len(bundle.nodes),
            "edges": len(bundle.edges),
            "messages": len(bundle.messages),
        },
        "nodes": [
            {
                "id": node.id,
                "name": node.name,
                "type": node.etype.value,
                "type_label": ENTITY_LABEL[node.etype],
                "description": node.description,
                "aliases": node.aliases,
                "message_ids": node.message_ids,
                "mention_count": node.mention_count,
            }
            for node in bundle.nodes
        ],
        "edges": [
            {
                "id": edge.id,
                "from": edge.from_node,
                "to": edge.to_node,
                "type": edge.rtype.value,
                "type_label": RELATION_LABEL[edge.rtype],
                "description": edge.description,
                "weight": edge.weight,
                "support": edge.support,
            }
            for edge in bundle.edges
        ],
        "messages": messages,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: object) -> str:
    """CSV 不是纯文本：以 = + - @ 开头的单元格会被 Excel 当公式执行。

    模型写的 description、用户粘贴的标题都可能以这些字符开头，
    导出的文件一被双击打开就等于替别人跑了一段公式，所以统一前置单引号。
    """
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIX) else text


def build_csv(bundle: Bundle) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["记录类型", "ID", "名称/起点", "类型/关系", "终点", "说明", "提及/支持", "来源消息"]
    )
    for node in bundle.nodes:
        writer.writerow(
            [
                "实体",
                node.id,
                _csv_cell(node.name),
                ENTITY_LABEL[node.etype],
                "",
                _csv_cell(node.description),
                node.mention_count,
                _csv_cell(_source_titles(bundle, node)),
            ]
        )
    node_by_id = bundle.node_by_id
    for edge in bundle.edges:
        left = node_by_id.get(edge.from_node)
        right = node_by_id.get(edge.to_node)
        writer.writerow(
            [
                "关系",
                edge.id,
                _csv_cell(left.name if left else ""),
                RELATION_LABEL[edge.rtype],
                _csv_cell(right.name if right else ""),
                _csv_cell(edge.description),
                edge.support,
                "",
            ]
        )
    return buffer.getvalue()


def build_mermaid(bundle: Bundle) -> str:
    """Mermaid：文本即图。节点用 id（保证唯一），标签里放中文名与类型。"""

    # Mermaid 的标签语法里，方括号/引号/分号/百分号都能提前结束或改变形状，
    # 所以不是"转义一个引号"就够——把这些字符统一换成空格，图才会按预期画出来。
    _SPECIAL = str.maketrans({ch: " " for ch in '[]{}()<>"`;|%'})

    def label(text: str) -> str:
        cleaned = " ".join(str(text or "").split()).translate(_SPECIAL).strip()
        return cleaned or "（未命名）"

    lines = ["%% 信息图谱（仅含人工采纳的条目）", "graph LR"]
    for node in bundle.nodes:
        lines.append(
            f'  {node.id}["{label(node.name)}<br/>{ENTITY_LABEL[node.etype]}"]'
        )
    node_by_id = bundle.node_by_id
    for edge in bundle.edges:
        if edge.from_node not in node_by_id or edge.to_node not in node_by_id:
            continue
        lines.append(f"  {edge.from_node} -->|{RELATION_LABEL[edge.rtype]}| {edge.to_node}")
    for node in bundle.nodes:
        lines.append(f"  class {node.id} {node.etype.value};")
    lines += [
        "  classDef person fill:#f6e7c1,stroke:#8a6d3b,color:#2b2b2b;",
        "  classDef organization fill:#dce9f5,stroke:#3b5f8a,color:#2b2b2b;",
        "  classDef place fill:#dff0e0,stroke:#3c7a4a,color:#2b2b2b;",
        "  classDef event fill:#f5dede,stroke:#8a3b3b,color:#2b2b2b;",
        "  classDef concept fill:#e8e2f5,stroke:#5f4a8a,color:#2b2b2b;",
        "  classDef object fill:#f2ecd9,stroke:#7a6a3a,color:#2b2b2b;",
        "  classDef time fill:#e6e6e6,stroke:#666666,color:#2b2b2b;",
        "  classDef quantity fill:#e6e6e6,stroke:#666666,color:#2b2b2b;",
        "  classDef other fill:#eeeeee,stroke:#777777,color:#2b2b2b;",
    ]
    return "\n".join(lines)


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _xml_text(value: object) -> str:
    """GraphML 是严格 XML：模型偶尔吐出 \x00–\x1f 的控制字符，直接塞进去会让整份文件解析失败。"""
    return xml_escape(_CONTROL_CHARS.sub("", "" if value is None else str(value)))


def build_graphml(bundle: Bundle) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:schemaLocation="http://graphml.graphdrawing.org/xmlns '
        'http://graphml.graphdrawing.org/xmlns/1.0/graphml.xsd">',
        '  <key id="label" for="all" attr.name="label" attr.type="string"/>',
        '  <key id="type" for="all" attr.name="type" attr.type="string"/>',
        '  <key id="description" for="all" attr.name="description" attr.type="string"/>',
        '  <key id="mentions" for="node" attr.name="mentions" attr.type="int"/>',
        '  <key id="weight" for="edge" attr.name="weight" attr.type="double"/>',
        '  <key id="support" for="edge" attr.name="support" attr.type="int"/>',
        '  <graph id="info-graph" edgedefault="directed">',
    ]
    for node in bundle.nodes:
        lines.append(
            f'    <node id="{node.id}">'
            f'<data key="label">{_xml_text(node.name)}</data>'
            f'<data key="type">{node.etype.value}</data>'
            f'<data key="description">{_xml_text(node.description)}</data>'
            f'<data key="mentions">{node.mention_count}</data>'
            "</node>"
        )
    for edge in bundle.edges:
        lines.append(
            f'    <edge id="{edge.id}" source="{edge.from_node}" target="{edge.to_node}">'
            f'<data key="label">{xml_escape(RELATION_LABEL[edge.rtype])}</data>'
            f'<data key="type">{edge.rtype.value}</data>'
            f'<data key="description">{_xml_text(edge.description)}</data>'
            f'<data key="weight">{edge.weight}</data>'
            f'<data key="support">{edge.support}</data>'
            "</edge>"
        )
    lines += ["  </graph>", "</graphml>"]
    return "\n".join(lines)


_PALETTE: dict[EntityType, str] = {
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


def build_html(bundle: Bundle) -> str:
    """单文件交互图谱：离线可开，点节点看详情，不依赖任何外部脚本。"""
    positions = graph_service.layout(bundle.nodes, bundle.edges, width=960.0, height=620.0)
    nodes_payload = [
        {
            "id": node.id,
            "name": node.name,
            "type_label": ENTITY_LABEL[node.etype],
            "description": node.description,
            "aliases": node.aliases,
            "mentions": node.mention_count,
            "sources": _source_titles(bundle, node),
            "x": round(positions.get(node.id, (480.0, 310.0))[0], 1),
            "y": round(positions.get(node.id, (480.0, 310.0))[1], 1),
            "color": _PALETTE.get(node.etype, "#9a9a9a"),
        }
        for node in bundle.nodes
    ]
    edges_payload = [
        {
            "from": edge.from_node,
            "to": edge.to_node,
            "label": RELATION_LABEL[edge.rtype],
            "description": edge.description,
            "support": edge.support,
        }
        for edge in bundle.edges
    ]
    data = json.dumps({"nodes": nodes_payload, "edges": edges_payload}, ensure_ascii=False).replace(
        "</", "<\\/"
    )
    generated = _stamp(bundle.generated_at)
    legend = "".join(
        f'<span class="lg"><i style="background:{_PALETTE[etype]}"></i>{ENTITY_LABEL[etype]}</span>'
        for etype in sorted({node.etype for node in bundle.nodes}, key=lambda item: item.value)
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{bundle.title} · {generated}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:#f4f1e9; color:#23211d;
         font-family: "Songti SC", "Noto Serif SC", Georgia, serif; }}
  header {{ padding:24px 32px 10px; border-bottom:1px solid #d8d2c2; }}
  h1 {{ margin:0 0 6px; font-size:25px; letter-spacing:.06em; font-weight:600; }}
  .meta {{ font-family: ui-monospace, Menlo, Consolas, monospace; font-size:12px; color:#6d6759; }}
  .legend {{ display:flex; gap:14px; flex-wrap:wrap; margin-top:10px; font-size:12px; color:#55503f; }}
  .lg {{ display:inline-flex; align-items:center; gap:6px; }}
  .lg i {{ width:9px; height:9px; border-radius:50%; display:inline-block; }}
  main {{ display:grid; grid-template-columns:minmax(0,1fr) 320px; }}
  #stage {{ position:relative; height:calc(100vh - 152px); min-height:460px; }}
  svg {{ width:100%; height:100%; display:block; }}
  aside {{ border-left:1px solid #d8d2c2; padding:20px 22px; overflow:auto;
           height:calc(100vh - 152px); background:#faf8f1; }}
  aside h2 {{ font-size:16px; margin:4px 0 8px; }}
  aside .type {{ font-size:11px; letter-spacing:.14em; color:#8a8271; }}
  aside p {{ font-size:13px; line-height:1.7; color:#4a463c; }}
  aside .k {{ font-size:11px; color:#8a8271; margin-top:14px; line-height:1.7; }}
  footer {{ padding:8px 32px; border-top:1px solid #d8d2c2; font-size:11px; color:#8a8271;
            font-family: ui-monospace, Menlo, Consolas, monospace; }}
  .edge {{ stroke:#b9b2a0; stroke-width:1; }}
  .node circle {{ stroke:#faf8f1; stroke-width:2; cursor:pointer; }}
  .node text {{ font-size:11px; fill:#2b2820; pointer-events:none; }}
  .dim {{ opacity:.15; }}
</style>
</head>
<body>
<header>
  <h1>{bundle.title}</h1>
  <div class="meta">生成 {generated} · {len(bundle.nodes)} 实体 · {len(bundle.edges)} 关系 · {len(bundle.messages)} 条来源消息</div>
  <div class="legend">{legend}</div>
</header>
<main>
  <div id="stage"><svg id="canvas" viewBox="0 0 960 620" preserveAspectRatio="xMidYMid meet"></svg></div>
  <aside>
    <div class="type" id="d-type">节点详情</div>
    <h2 id="d-name">点一个节点</h2>
    <p id="d-desc">图上的每一条都经过人工采纳；被驳回的条目不在其中。</p>
    <div class="k" id="d-meta"></div>
  </aside>
</main>
<footer>CreatorFlow · 消息信息图谱 · 仅含人工采纳条目</footer>
<script>
const DATA = {data};
const NS = "http://www.w3.org/2000/svg";
const svg = document.getElementById("canvas");
const byId = Object.fromEntries(DATA.nodes.map(n => [n.id, n]));
const adj = {{}};
DATA.edges.forEach(e => {{
  (adj[e.from] = adj[e.from] || new Set()).add(e.to);
  (adj[e.to] = adj[e.to] || new Set()).add(e.from);
}});
function el(tag, attrs) {{
  const node = document.createElementNS(NS, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  return node;
}}
const gEdges = el("g", {{}});
const gNodes = el("g", {{}});
svg.append(gEdges, gNodes);
DATA.edges.forEach(e => {{
  const a = byId[e.from], b = byId[e.to];
  if (!a || !b) return;
  const line = el("line", {{x1:a.x, y1:a.y, x2:b.x, y2:b.y, class:"edge"}});
  line.dataset.from = e.from; line.dataset.to = e.to;
  gEdges.append(line);
}});
DATA.nodes.forEach(n => {{
  const g = el("g", {{class:"node", transform:`translate(${{n.x}},${{n.y}})`}});
  g.dataset.id = n.id;
  const r = 7 + Math.min(9, n.mentions);
  g.append(el("circle", {{r:r, fill:n.color}}));
  const t = el("text", {{x:r+5, y:4}});
  t.textContent = n.name;
  g.append(t);
  gNodes.append(g);
}});
function clearSelection() {{
  document.querySelectorAll(".node").forEach(n => n.classList.remove("dim"));
  document.querySelectorAll(".edge").forEach(e => e.classList.remove("dim"));
}}
function select(id) {{
  clearSelection();
  const keep = adj[id] || new Set();
  document.querySelectorAll(".node").forEach(n => {{
    if (n.dataset.id !== id && !keep.has(n.dataset.id)) n.classList.add("dim");
  }});
  document.querySelectorAll(".edge").forEach(e => {{
    if (e.dataset.from !== id && e.dataset.to !== id) e.classList.add("dim");
  }});
  const n = byId[id];
  document.getElementById("d-type").textContent = n.type_label;
  document.getElementById("d-name").textContent = n.name;
  document.getElementById("d-desc").textContent = n.description || "（模型未给说明）";
  document.getElementById("d-meta").textContent =
    `提及 ${{n.mentions}} 次 · 来源：${{n.sources}}` +
    (n.aliases && n.aliases.length ? ` · 别名：${{n.aliases.join("、")}}` : "");
}}
gNodes.addEventListener("click", ev => {{
  const g = ev.target.closest(".node");
  if (g) select(g.dataset.id);
}});
svg.addEventListener("click", ev => {{
  if (!ev.target.closest(".node")) clearSelection();
}});
</script>
</body>
</html>"""


_BUILDERS = {
    ExportFormat.markdown: build_markdown,
    ExportFormat.json: build_json,
    ExportFormat.csv: build_csv,
    ExportFormat.mermaid: build_mermaid,
    ExportFormat.html: build_html,
    ExportFormat.graphml: build_graphml,
}


_BAD_IN_NAME = '<>:"/\\|?*'


def _slug(title: str) -> str:
    """把图谱名折成能当文件名的前缀。默认名回落到 graph。"""
    text = "".join(" " if ch in _BAD_IN_NAME or ch.isspace() else ch for ch in str(title or ""))
    text = "-".join(part for part in text.split("-") if part).strip(" .-")[:24]
    return "graph" if not text or text == TITLE else text


def _target_path(
    settings: Settings, fmt: ExportFormat, generated_at: datetime, *, slug: str = "graph"
) -> Path:
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    base = f"{slug}-{_file_stamp(generated_at)}"
    candidate = settings.export_dir / f"{base}{EXPORT_SUFFIX[fmt]}"
    index = 2
    while candidate.exists():
        candidate = settings.export_dir / f"{base}-{index}{EXPORT_SUFFIX[fmt]}"
        index += 1
    return candidate


def mapping_path_for(path: Path) -> Path:
    """反查表的固定命名：与导出件同目录、同前缀，UI 不用再记状态。"""
    return path.with_name(f"{path.stem}-反查表.txt")


def _write_exclusive(path: Path, content: str) -> Path:
    """独占创建目标文件。

    文件名精确到秒，`path.exists()` 到真正写入之间还有一段窗口——两次导出落在同一秒，
    后写的那份会把先写的悄悄替换掉。用 "x" 打开，撞名就换 -2、-3，谁都不会被覆盖。
    """
    candidate = path
    index = 2
    while True:
        try:
            with candidate.open("x", encoding="utf-8") as handle:
                handle.write(content)
            return candidate
        except FileExistsError:
            candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
            index += 1


def write_one(
    repo: Repository,
    settings: Settings,
    fmt: ExportFormat,
    bundle: Bundle,
    *,
    include_full_sources: bool = False,
    redact_export: bool = False,
    terms: tuple[str, ...] = (),
) -> ExportRecord:
    try:
        if fmt is ExportFormat.markdown:
            content = build_markdown(bundle, include_full_sources=include_full_sources)
        elif fmt is ExportFormat.json:
            content = build_json(bundle, include_full_sources=include_full_sources)
        else:
            content = _BUILDERS[fmt](bundle)
    except Exception as exc:  # pragma: no cover - 生成器自身的意外
        raise ServiceError(f"{EXPORT_LABEL[fmt]} 生成失败：{exc}") from exc

    # 脱敏只作用在**离开本机的那份文本**上：库里、界面里仍然是原文，
    # 否则审核时看到 〔电话1〕 根本没法判断这条信息对不对。
    redaction = None
    if redact_export:
        redaction = redact_service.redact(content, extra=terms)
        content = redaction.text

    path = _write_exclusive(
        _target_path(settings, fmt, bundle.generated_at, slug=_slug(bundle.title)), content
    )
    # 反查表在正文之后写：正文没落盘就先写反查表，导出目录里会留下一份指向不存在文件的表。
    if redaction is not None and redaction.changed:
        try:
            mapping_path_for(path).write_text(
                redact_service.redact_mapping_text(redaction.mapping), encoding="utf-8"
            )
        except OSError as exc:  # pragma: no cover - 磁盘写失败极少见
            raise ServiceError(f"反查表写入失败：{exc}") from exc
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    record = ExportRecord(
        id=new_id("export"),
        export_format=fmt,
        file_path=str(path),
        file_sha256=digest,
        node_count=len(bundle.nodes),
        edge_count=len(bundle.edges),
        message_count=len(bundle.messages),
        created_at=utcnow(),
    )
    repo.add_export(record)
    repo.add_event(
        ReviewEvent(
            id=new_id("review"),
            target_type=TargetType.export,
            target_id=record.id,
            action=EventAction.exported,
            after_text=path.name,
            actor_type=ActorType.human,
            actor_label="local_user",
            note=f"{EXPORT_LABEL[fmt]} · {len(bundle.nodes)} 实体 / {len(bundle.edges)} 关系",
            created_at=utcnow(),
        )
    )
    return record


def export_formats(
    repo: Repository,
    settings: Settings,
    formats: Iterable[ExportFormat],
    *,
    include_full_sources: bool = False,
    redact_export: bool = False,
    terms: tuple[str, ...] = (),
    version_id: str | None = None,
    title: str = TITLE,
) -> list[ExportRecord]:
    chosen = list(dict.fromkeys(formats))
    if not chosen:
        raise ServiceError("至少选一种导出格式。")
    bundle = snapshot(repo, version_id=version_id, title=title)
    return [
        write_one(
            repo,
            settings,
            fmt,
            bundle,
            include_full_sources=include_full_sources,
            redact_export=redact_export,
            terms=terms,
        )
        for fmt in chosen
    ]
