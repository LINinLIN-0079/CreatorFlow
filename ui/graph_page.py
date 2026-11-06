"""④ 信息图谱 —— 从 ③ 页里独立出来的一页。

为什么单独成页：图谱不是审核的附注，它是「这批说法到底在讲什么」的全景。
压在审核卡下面，三十多个点永远只露出半张；独立成页才能给画布足够的高度和不打架的背景。

本页只做三件事：报数（已确认几条、连了多少条）、画图（可拖动、按分类上色）、给下一步。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from services import graph_service as gs
from ui import components as c
from ui import graph_view
from ui.common import footer, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"


def render(settings: Settings) -> None:
    repo = get_repo(settings)
    project_id, project = require_project(repo)
    llm = get_llm(settings)

    nodes = []
    edges = []
    if project:
        nodes, edges = gs.from_rows(
            repo.list_info_nodes(project_id), repo.list_info_edges(project_id)
        )
    by_kind: dict[str, int] = {}
    for node in nodes:
        by_kind[node.kind] = by_kind.get(node.kind, 0) + 1
    missing = by_kind.get("missing_info", 0)
    model_edges = sum(1 for edge in edges if edge.origin == "model")

    c.page_header(
        "信息图谱",
        "每条已人工确认的说法是一个点，线是它跟别的说法之间的关系。拖一颗球，连着的会跟着动。",
        eyebrow=f"CREATORFLOW · ④ 信息图谱 · V{VERSION}",
        readout=[
            ("说法", f"{len(nodes)} 条"),
            ("关系", f"{len(edges)} 条"),
            # 口径说明：画布只画模型判定的边，数字要交代清楚
            ("其中模型判定", f"{model_edges} 条"),
            ("缺资料", f"!{missing}" if missing else "0"),
        ],
        page_key="graph",
    )
    # 这一页的主角是图：横幅压成一行，把画布提进首屏
    if settings.effective_mode == "mock":
        c.hint("离线演示模式 · 不联网 · 固定样例，不代表模型真实能力")

    if not project:
        c.empty("先建一个项目", "① 页建好项目、审过几条主张之后，这一页才有东西可画。")
        footer(settings, VERSION)
        return

    graph_view.render_graph_block(repo, project, llm, page=True)

    if not nodes:
        c.next_step(
            "回 ③ 内容编辑与审核 把主张逐条确认",
            "只有人工确认过的说法才会进图谱——模型不能自己往里塞",
        )
    elif model_edges == 0:
        c.next_step(
            "点上面的「让模型找连接」",
            "同源说法已经用虚线圈归了簇，跨资料的关系要靠模型判一次",
        )
    else:
        c.next_step(
            "去 ⑤ 导出与历史 生成交付文件",
            "待核实清单会跟着文件走，图只影响你怎么理解，不影响导出内容",
        )

    footer(settings, VERSION)
