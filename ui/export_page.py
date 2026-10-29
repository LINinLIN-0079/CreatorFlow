"""页面 ④ 导出与历史。

导出这件事的设计取向：**不美化、不隐藏**。文件开头就报待核实条数，
正文里每条主张带状态与来源，末尾附清单与审核记录。审核没做完也能导出（交初稿），
但风险必须跟着文件一起走。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from services import export_service
from services.errors import ServiceError
from services.review_service import review_summary
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_repo, require_project

VERSION = "0.1.0"

TYPE_ZH = {"short_video_script": "短视频脚本", "social_post": "社交文案"}


def _summary_table(repo, project_id: str) -> int:
    rows = review_summary(repo, project_id)
    if not rows:
        st.info("这个项目还没有任何内容可审核。")
        return 0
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
    return sum(r.pending for r in rows)


def _export_tab(repo, project_id: str, settings: Settings) -> None:
    pending_total = _summary_table(repo, project_id)
    if pending_total:
        st.warning(
            f"还有 **{pending_total} 条**待核实主张。它们会原样出现在导出文件的「待核实清单」里——"
            "系统不会替你把它标成已确认，这是刻意设计。"
        )
    else:
        st.success("全部主张均已人工处理，导出文件里不会出现待核实项。")

    st.divider()
    left, right = st.columns([1, 3])
    with left:
        clicked = st.button("生成 Markdown 导出", type="primary")
    with right:
        st.caption(
            "导出内容 = 策略 + 已生成的内容（脚本 / 口播文案 / 社交文案）+ 来源清单 + 待核实清单 + 审核记录。"
            "文件名形如 `prj_xxx_20261029-1233_s1-v1-p1.md`。"
        )

    if clicked:
        try:
            result = export_service.export_markdown(
                project_id, repo=repo, export_dir=settings.export_dir
            )
        except ServiceError as exc:
            st.error(f"导出失败：{exc.message_zh}")
        else:
            st.success(f"已导出：{result.filename}（待核实 {result.doc.pending_count} 条）")
            data = result.path.read_bytes()
            st.download_button(
                "下载这份 Markdown",
                data=data,
                file_name=result.filename,
                mime="text/markdown",
                key=f"download-{result.record.id}",
            )

    with st.expander("导出内容预览（导出前就能看）", expanded=False):
        try:
            doc = export_service.build_markdown(project_id, repo=repo)
        except ServiceError as exc:
            st.error(f"预览失败：{exc.message_zh}")
        else:
            st.caption(
                f"约 {len(doc.markdown)} 字符 · 待核实 {doc.pending_count} 条 / 共 {doc.total_claim_count} 条主张"
            )
            st.code(doc.markdown, language="markdown")


def _history_tab(repo, project_id: str) -> None:
    records = repo.list_exports(project_id)
    if not records:
        st.info("还没有导出记录。")
    else:
        st.dataframe(
            [
                {
                    "导出时间": f"{r.created_at:%Y-%m-%d %H:%M}",
                    "文件": r.file_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1],
                    "版本": f"s{r.strategy_version or '-'}/v{r.video_version or '-'}/p{r.post_version or '-'}",
                    "待核实": r.pending_claim_count,
                    "总主张": r.total_claim_count,
                    "sha256": r.file_sha256[:12],
                }
                for r in records
            ],
            width="stretch",
            hide_index=True,
        )

    st.divider()
    st.markdown("### 操作时间线")
    events = repo.list_events(project_id, limit=100)
    if not events:
        st.caption("还没有操作记录。")
        return
    st.dataframe(
        [
            {
                "时间": f"{e.created_at:%m-%d %H:%M}",
                "动作": e.action,
                "对象": f"{e.target_type} v{e.target_version or '-'}",
                "状态变化": (f"{e.before_status} → {e.after_status}" if e.after_status else ""),
                "操作者": f"{e.actor_type}（{e.actor_label}）",
                "备注": e.note,
            }
            for e in events
        ],
        width="stretch",
        hide_index=True,
    )


def render(settings: Settings) -> None:
    page_header("导出与历史", "带风险的导出：正文 + 待核实清单 + 审核记录", icon="④")
    mode_banner(settings)
    repo = get_repo(settings)

    project_id, project = require_project(repo)
    if not project:
        st.info("请先在「① 项目与资料」里新建项目或载入一个演示示例。")
        footer(settings, VERSION)
        return

    st.caption(f"当前项目：**{project.name}**")
    export_tab, history_tab = st.tabs(["📤 导出", "🕒 历史与审核记录"])
    with export_tab:
        _export_tab(repo, project_id, settings)
    with history_tab:
        _history_tab(repo, project_id)

    footer(settings, VERSION)
