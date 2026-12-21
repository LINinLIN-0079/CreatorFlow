"""④ 导出：把图谱变成别人能打开的文件。

设计上只做两件事，但都要求"说清楚"：
1. 导出的**是什么**——节点数、关系数、来源消息数、文件指纹，写在按钮旁边；
2. 导出的**到哪里**——路径直接给全文，配一个"打开文件夹"（Windows 下有效）。

六种格式可以一次全选。它们读的是同一份快照，所以同一次导出的
Markdown / JSON / CSV 一定描述同一张图，不会因为中间改了审核状态而对不上。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import streamlit as st

from config.settings import Settings
from config.version import __version__
from core.enums import EXPORT_LABEL, EXPORT_SUFFIX, ExportFormat
from services import export_service, graph_service, preferences, review_service
from services.errors import ServiceError
from ui import common, components, flash, runtime

_DEFAULT = (ExportFormat.markdown, ExportFormat.json, ExportFormat.mermaid)


@st.cache_data(show_spinner=False)
def _read_bytes(path: str, mtime: float, size: int) -> bytes:
    """按 (路径, 修改时间, 大小) 缓存导出件内容。

    以前每次刷新都 `read_bytes()` 一遍全部历史导出——打开"含原文全文"的
    Markdown 时，一次页面刷新就要把几 MB 重新读进内存。文件没变就复用。
    """
    return Path(path).read_bytes()


def _readout(stats: dict[str, int], history: int) -> list[tuple[str, str]]:
    return [
        ("节点", str(stats["nodes"])),
        ("关系", str(stats["edges"])),
        ("来源消息", str(stats["messages"])),
        ("历史导出", str(history)),
    ]


def _open_folder(path: Path) -> None:
    """在文件管理器里定位到导出件。非 Windows 或失败都不吵，只提示路径。"""
    try:
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(path)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])  # noqa: S603,S607
    except OSError:
        pass


def _format_picker(prefs: preferences.Preferences) -> list[ExportFormat]:
    st.caption("选一种或几种。它们读的是同一份图谱快照，内容一定互相对得上。")
    defaults = set(prefs.export_formats) or set(_DEFAULT)
    chosen: list[ExportFormat] = []
    columns = st.columns(3)
    for index, fmt in enumerate(ExportFormat):
        with columns[index % 3]:
            # 默认勾选来自设置页；用户临时改选只影响这一次。
            st.session_state.setdefault(f"fmt_{fmt.value}", fmt in defaults)
            checked = st.checkbox(EXPORT_LABEL[fmt], key=f"fmt_{fmt.value}")
            if checked:
                chosen.append(fmt)
    return chosen


def _mime(fmt: ExportFormat) -> str:
    return {
        ExportFormat.markdown: "text/markdown",
        ExportFormat.json: "application/json",
        ExportFormat.csv: "text/csv",
        ExportFormat.mermaid: "text/plain",
        ExportFormat.html: "text/html",
        ExportFormat.graphml: "application/xml",
    }.get(fmt, "application/octet-stream")


def _result_block(records) -> None:
    if not records:
        return
    components.section("02", "这次导出的文件", "点按钮直接下载")
    for record in records:
        path = Path(record.file_path)
        cols = st.columns([4, 2, 2])
        with cols[0]:
            st.markdown(f"**{path.name}**")
            st.caption(
                f"{EXPORT_LABEL[record.export_format]} · {record.node_count} 节点 / "
                f"{record.edge_count} 关系 · sha256 `{record.file_sha256[:12]}…`"
            )
        with cols[1]:
            if path.is_file():
                stamp = path.stat()
                st.download_button(
                    "下载",
                    data=_read_bytes(str(path), stamp.st_mtime, stamp.st_size),
                    file_name=path.name,
                    mime=_mime(record.export_format),
                    key=f"dl_{record.id}",
                    use_container_width=True,
                )
        with cols[2]:
            if st.button("打开文件夹", key=f"op_{record.id}", use_container_width=True):
                _open_folder(path)
        mapping = export_service.mapping_path_for(path)
        if mapping.is_file():
            st.caption(f"脱敏反查表：`{mapping.name}`（与导出件同目录，同样不要外发）")
    st.caption(f"导出目录：`{Path(records[0].file_path).parent}`")


def _preview(repo, *, version_id: str | None, title: str) -> None:
    # 预览按需生成：以前每次刷新都会 snapshot + build_markdown 一遍，
    # 只为了折叠面板里那 4000 字——用户没点开的时候，这些计算纯属白做。
    if not st.checkbox("先看看 Markdown 长什么样", key="cf_export_preview", value=False):
        return
    try:
        bundle = export_service.snapshot(repo, version_id=version_id, title=title)
    except ServiceError as exc:
        components.note(exc.message_zh, tone="bad")
        return
    st.code(export_service.build_markdown(bundle)[:4000], language="markdown")


def _history(repo) -> None:
    records = repo.list_exports(limit=20)
    if not records:
        st.caption("还没有导出记录。")
        return
    components.section("03", "导出历史", "每次都留了指纹，发出去的是哪一版对得上")
    components.table(
        ["时间", "格式", "文件", "规模"],
        [
            [
                record.created_at.astimezone().strftime("%m-%d %H:%M"),
                EXPORT_SUFFIX[record.export_format],
                Path(record.file_path).name,
                f"{record.node_count}N / {record.edge_count}E",
            ]
            for record in records
        ],
    )
    st.caption("同样的审核结果 + 同样的格式 = 同样的内容；sha256 相同就是同一份文件。")


def render(settings: Settings) -> None:
    repo = runtime.get_repo(settings)
    stats = graph_service.stats(repo)
    components.page_header(
        "导出",
        "图谱可以同时导出成六种格式：人读的、机器读的、能贴进文档的、能拖进图分析工具的。",
        eyebrow="CREATORFLOW · 04 导出",
        readout=_readout(stats, repo.count_exports()),
        page_key="export",
    )

    flash.show()
    summary = review_service.summarize(repo)
    if stats["nodes"] == 0 and not repo.list_versions(limit=1):
        components.empty(
            "还没有可导出的图谱",
            "先去 ② 采纳条目、③ 生成图谱，再回来导出。",
        )
        _history(repo)
        common.footer(settings, __version__, page="导出")
        return

    components.section("01", "选择格式", f"{stats['nodes']} 节点 / {stats['edges']} 关系")
    if summary.pending:
        components.note(f"还有 {summary.pending} 条待审。它们不会进导出——导出只包含已采纳的内容。")

    prefs = preferences.load(settings.db_path.parent)
    chosen = _format_picker(prefs)

    # 导出哪一版：默认当前图，也可以导某一版快照（快照是"那一刻"的图，不受后来的改动影响）。
    versions = repo.list_versions(limit=20)
    version_labels = {"": f"当前图谱（{stats['nodes']} 节点 / {stats['edges']} 关系）"}
    for version in versions:
        version_labels[version.id] = (
            f"{version.label}　·　{version.node_count} 节点 / {version.edge_count} 关系"
        )
    source = st.columns([1.4, 1.4, 1.6], gap="small")
    picked_version = source[0].selectbox(
        "导出哪一版",
        options=list(version_labels),
        format_func=lambda key: version_labels[key],
        key="cf_export_version",
        disabled=not versions,
    )
    source[1].caption(
        f"共 {len(versions)} 版快照，③ 页可以存新的。" if versions else "还没有快照；③ 页存一版就能按版本导出。"
    )
    if prefs.redact_export:
        st.caption(
            "导出前脱敏已开启（设置 04）：电话/证件/邮箱/自定义词会被换成占位符，"
            "并在同目录写一份反查表。"
        )
    if st.button("生成导出文件", type="primary", disabled=not chosen):
        try:
            records = export_service.export_formats(
                repo,
                settings,
                chosen,
                include_full_sources=prefs.include_full_sources,
                redact_export=prefs.redact_export,
                terms=prefs.terms,
                version_id=picked_version or None,
                title=prefs.graph_name,
            )
        except ServiceError as exc:
            st.error(exc.message_zh)
        else:
            st.session_state["cf_exported"] = [record.id for record in records]
            flash.put(f"已生成 {len(records)} 个文件，见下方列表。")
            st.rerun()

    wanted = set(st.session_state.get("cf_exported", []))
    records = [record for record in repo.list_exports(limit=12) if record.id in wanted]
    _result_block(records)
    _preview(repo, version_id=picked_version or None, title=prefs.graph_name)
    _history(repo)
    common.footer(settings, __version__, page="导出")
