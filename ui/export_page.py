"""页面 ④ 导出与历史。

导出这件事的设计取向：**不美化、不隐藏**。文件开头就报待核实条数，
正文里每条主张带状态与来源，末尾附清单与审核记录。审核没做完也能导出（交初稿），
但风险必须跟着文件一起走。

本轮新增三件事（用户反馈）：
1. 能选**导出哪些部分**（策略 / 脚本 / 口播 / 社交 / 来源 / 待核实 / 审核记录）；
2. 能改**导出到哪个文件夹**（默认 `exports/`，可填绝对路径）；
3. 导出成功后弹一个**「导出完成」窗口**，里面能一键打开文件所在文件夹。

本轮再补一件：**每一块都能按版本导出**（策略 / 脚本 / 口播 / 文案各自选 v1、v2…，
默认「最新」）。文案改坏了要拿回上一版去发，这是真实需求，所以版本必须可选。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import streamlit as st

from config.settings import Settings
from services import export_service
from services.errors import ServiceError
from services.review_service import review_summary
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_repo, require_project

VERSION = "0.1.0"

SESSION_EXPORT_DONE = "cf_export_done"

TYPE_ZH = {
    "short_video_script": "短视频脚本",
    "video_copy": "视频文案（口播稿）",
    "social_post": "社交文案",
}


def _open_in_explorer(path: Path) -> None:
    """在资源管理器里定位到文件（Windows）。失败时退化为打开父目录。"""
    try:
        if path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            subprocess.Popen(["explorer", str(path.parent if path.parent.exists() else Path.cwd())])
    except OSError:  # pragma: no cover - 只影响"打开文件夹"这一个便利按钮
        pass


@st.dialog("导出完成")
def _export_done_dialog(info: dict[str, object]) -> None:
    path = Path(str(info["path"]))
    st.success(f"已生成：{info['filename']}")
    st.caption(
        f"待核实 {info['pending']} 条 · 共 {info['total']} 条主张 · "
        f"包含 {info['parts']}"
    )
    st.markdown("**文件位置**")
    st.code(str(path), language="text")

    left, right = st.columns(2)
    if left.button("📂 打开所在文件夹", key="cf_dlg_open_folder"):
        _open_in_explorer(path)
    try:
        data = path.read_bytes()
    except OSError:
        data = b""
    if data:
        right.download_button(
            "⬇️ 下载这份 Markdown",
            data=data,
            file_name=path.name,
            mime="text/markdown",
            key="cf_dlg_download",
        )
    if st.button("关闭", key="cf_dlg_close"):
        st.rerun()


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


def _version_options(repo, project_id: str) -> tuple[list[int], dict[str, list[int]]]:
    """各部件现有哪些版本（降序）。没有生成过的部件返回空列表。"""
    strategies = [s.version for s in repo.list_strategies(project_id)]
    by_type: dict[str, list[int]] = {}
    for draft in repo.list_contents(project_id):
        by_type.setdefault(draft.content_type.value, []).append(draft.version)
    for versions in by_type.values():
        versions.sort(reverse=True)
    return strategies, by_type


def _version_picker(label: str, part: str, parts: list[str], versions: list[int], key: str):
    """选一块的版本；该块没勾选就不显示。返回 int 或 None（None = 最新）。"""
    if part not in parts:
        return None
    if not versions:
        st.caption(f"{label}：还没生成过")
        return None
    return st.selectbox(
        label,
        options=[None, *versions],
        index=0,
        format_func=lambda v: "最新" if v is None else f"v{v}",
        key=f"cf_export_ver_{key}",
        help="选「最新」就跟着最新一版走；选具体版本用于回滚导出（比如上周发过的 v2）。",
    )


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
    st.markdown("#### 导出设置")
    parts = st.multiselect(
        "导出哪些部分",
        options=list(export_service.PARTS),
        default=list(export_service.PARTS),
        format_func=lambda part: export_service.PARTS_ZH.get(part, part),
        key="cf_export_parts",
        help="章节号是固定的（2 脚本 / 3 口播 / 4 社交 / 5 来源 / 6 待核实 / 7 审核 / 8 说明），"
        "少勾一类就空着，方便不同项目横向比对。",
    )
    st.markdown("##### 每一块用哪一版")
    strategy_versions, content_versions = _version_options(repo, project_id)
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        strategy_version = _version_picker(
            "传播策略", export_service.PART_STRATEGY, parts, strategy_versions, "strategy"
        )
    with col2:
        video_version = _version_picker(
            "短视频脚本",
            export_service.PART_VIDEO,
            parts,
            content_versions.get("short_video_script", []),
            "video",
        )
    with col3:
        copy_version = _version_picker(
            "视频文案（口播稿）",
            export_service.PART_COPY,
            parts,
            content_versions.get("video_copy", []),
            "copy",
        )
    with col4:
        post_version = _version_picker(
            "社交文案",
            export_service.PART_POST,
            parts,
            content_versions.get("social_post", []),
            "post",
        )

    if not any(
        v is not None
        for v in (strategy_version, video_version, copy_version, post_version)
    ) and not parts:
        st.caption("先勾选至少一部分，才会有版本可选。")

    export_dir_text = st.text_input(
        "导出到哪个文件夹",
        value=str(settings.export_dir),
        key="cf_export_dir",
        help="可以填绝对路径（例如 D:\\交付\\CreatorFlow）。文件夹不存在会自动创建。",
    )

    left, right = st.columns([1, 3])
    with left:
        clicked = st.button("生成 Markdown 导出", type="primary", disabled=not parts)
    with right:
        st.caption(
            "不复选任何部分时按钮不可用——空文件没有意义。"
            "文件名形如 `prj_xxx_20261029-1233_s1-v1-p1.md`。"
        )

    if clicked:
        try:
            result = export_service.export_markdown(
                project_id,
                repo=repo,
                export_dir=Path(export_dir_text.strip() or str(settings.export_dir)),
                parts=frozenset(parts),
                strategy_version=strategy_version,
                video_version=video_version,
                copy_version=copy_version,
                post_version=post_version,
            )
        except ServiceError as exc:
            st.error(f"导出失败：{exc.message_zh}")
        except OSError as exc:
            st.error(f"导出失败：写文件出错（{exc}）。检查这个路径是否可写。")
        else:
            st.session_state[SESSION_EXPORT_DONE] = {
                "path": str(result.path),
                "filename": result.filename,
                "pending": result.doc.pending_count,
                "total": result.doc.total_claim_count,
                "versions": (
                    f"策略 v{result.doc.strategy_version or '-'} · "
                    f"脚本 v{result.doc.video_version or '-'} · "
                    f"口播 v{result.doc.copy_version or '-'} · "
                    f"文案 v{result.doc.post_version or '-'}"
                ),
                "parts": "、".join(
                    export_service.PARTS_ZH.get(p, p) for p in result.doc.parts
                )
                or "（空）",
            }
            st.rerun()

    with st.expander("导出内容预览（导出前就能看，跟着上面的勾选变）", expanded=False):
        try:
            doc = export_service.build_markdown(
                project_id,
                repo=repo,
                parts=frozenset(parts),
                strategy_version=strategy_version,
                video_version=video_version,
                copy_version=copy_version,
                post_version=post_version,
            )
        except ServiceError as exc:
            st.error(f"预览失败：{exc.message_zh}")
        else:
            st.caption(
                f"约 {len(doc.markdown)} 字符 · 待核实 {doc.pending_count} 条 / "
                f"共 {doc.total_claim_count} 条主张"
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
                    "版本": (
                        f"s{r.strategy_version or '-'}/v{r.video_version or '-'}"
                        f"/c{r.copy_version or '-'}/p{r.post_version or '-'}"
                    ),
                    "待核实": r.pending_claim_count,
                    "总主张": r.total_claim_count,
                    "sha256": r.file_sha256[:12],
                }
                for r in records
            ],
            width="stretch",
            hide_index=True,
        )
        if st.button("📂 打开最近一次导出的文件夹", key="cf_open_last_export"):
            _open_in_explorer(Path(records[0].file_path))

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

    done = st.session_state.pop(SESSION_EXPORT_DONE, None)
    if isinstance(done, dict):
        _export_done_dialog(done)
