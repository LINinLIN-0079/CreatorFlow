"""页面 ④ 导出与历史。

P3 先把「审核进度总览 + 操作时间线」做实；真正的 Markdown 导出在 P4
（导出时必须带上「仍未核实」清单，这一条是需求书 §7 的硬要求）。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from services.review_service import review_summary
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_repo, require_project

VERSION = "0.1.0"

TYPE_ZH = {"short_video_script": "短视频脚本", "social_post": "社交文案"}


def _summary_table(repo, project_id: str) -> None:
    rows = review_summary(repo, project_id)
    if not rows:
        st.info("这个项目还没有任何内容可审核。")
        return
    st.dataframe(
        [
            {
                "内容": f"{TYPE_ZH.get(r.content_type, r.content_type)} v{r.version}",
                "标题": r.title,
                "待核实": r.pending,
                "已确认": r.confirmed,
                "已驳回": r.rejected,
                "总主张": r.total,
                "状态": "✅ 全部过审" if r.all_reviewed else "🟡 仍有待核实",
            }
            for r in rows
        ],
        width="stretch",
        hide_index=True,
    )
    pending_total = sum(r.pending for r in rows)
    if pending_total:
        st.warning(
            f"还有 **{pending_total} 条**待核实主张。导出时它们会原样出现在「仍需核实」清单里——"
            "系统不会替你把它标成已确认，这是刻意设计。"
        )
    else:
        st.success("全部主张均已人工处理。")


def render(settings: Settings) -> None:
    page_header("导出与历史", "审核进度总览与操作留痕；导出在 P4 接入", icon="④")
    mode_banner(settings)
    repo = get_repo(settings)

    project_id, project = require_project(repo)
    if not project:
        st.info("请先在「① 项目与资料」里新建项目或载入一个演示示例。")
        footer(settings, VERSION)
        return

    st.caption(f"当前项目：**{project.name}**")
    st.markdown("### 审核进度")
    _summary_table(repo, project_id)

    st.divider()
    st.markdown("### 操作时间线")
    events = repo.list_events(project_id, limit=100)
    if not events:
        st.caption("还没有操作记录。")
    else:
        st.dataframe(
            [
                {
                    "时间": f"{e.created_at:%m-%d %H:%M}",
                    "动作": e.action,
                    "对象": f"{e.target_type} {e.target_id[-8:]}",
                    "状态变化": (
                        f"{e.before_status} → {e.after_status}" if e.after_status else ""
                    ),
                    "操作者": e.actor_type,
                    "备注": e.note,
                }
                for e in events
            ],
            width="stretch",
            hide_index=True,
        )

    st.divider()
    st.info(
        "导出（Markdown，附「仍需核实」清单）将在 P4 接上；"
        "DOCX 与 PDF 属于加回清单，时间够才做。"
    )
    footer(settings, VERSION)
