"""页面 ④ 导出与历史。

这轮只改界面：把「导出先去哪儿、这次带多少风险、每一块用哪一版」三件事提到一屏内，
用 §01 导出内容 / §02 导出设置 / §03 预览三块纸面排版，页面顶上一条读数带直接报
待核实条数、勾了几个部件、导出过几次。导出逻辑、五个必留件（七部件勾选、每块按版本、
目录可改、完成弹窗、待核实清单跟文件走）一律原样保留。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import streamlit as st

from config.settings import Settings
from core.ids import local_time
from services import export_service
from services import vault_service
from services.errors import ServiceError
from services.redact_service import redact, redact_mapping_text
from services.review_service import review_summary
from ui import components as c
from ui import security_panel
from ui.common import footer, mode_banner
from ui.runtime import get_repo, require_project

VERSION = "0.1.0"

SESSION_EXPORT_DONE = "cf_export_done"
# 弹窗只闪一次；这份记录留着，让"关掉弹窗 / 刷新页面"之后还能下载上一次导出的文件。
SESSION_LAST_EXPORT = "cf_last_export"

TYPE_ZH = {
    "short_video_script": "短视频脚本",
    "video_copy": "视频文案（口播稿）",
    "social_post": "社交文案",
}


def _open_in_explorer(path: Path) -> None:
    """在资源管理器里定位到文件（Windows）。失败时明说，不静默。"""
    try:
        if path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            subprocess.Popen(
                ["explorer", str(path.parent if path.parent.exists() else Path.cwd())]
            )
    except OSError as exc:  # 只影响"打开文件夹"这个便利按钮，但要说出来
        st.warning(f"没能唤起资源管理器（{exc}）。文件其实已经写好了，路径见上方。")


def _redact_text(redacted: dict[str, object] | None) -> str:
    """弹窗里那一格：说清"藏了几处"，没藏就说没藏，失败就说失败。"""
    if redacted is None:
        return "这次没开（侧栏「导出前脱敏」关着）"
    if redacted.get("failed"):
        return "没能脱敏，文件是原文"
    count = int(redacted.get("count", 0))
    return "没有需要藏的字段" if not count else f"已藏 {count} 处"


def _apply_redaction(path: Path) -> dict[str, object]:
    """把导出的 Markdown 就地脱敏，并另存一份反查表。

    为什么是"就地改写"而不是"另存一份脱敏版"：甲方拿到的是文件本身，多一个
    `_脱敏.md` 只会让人拿错。反查表写在同一目录、名字带 `.映射表.txt`，用完自己删。
    """
    try:
        original = path.read_text(encoding="utf-8")
    except OSError as exc:
        st.warning(f"文件写好了，但读回来做脱敏时失败（{exc}）。这份导出**没有**脱敏。")
        return {"count": 0, "mapping_path": "", "failed": True}

    result = redact(original, extra=security_panel.redact_terms())
    if not result.changed:
        return {"count": 0, "mapping_path": ""}

    mapping_path = path.with_name(f"{path.stem}.映射表.txt")
    try:
        path.write_text(result.text, encoding="utf-8")
        mapping_path.write_text(redact_mapping_text(result.mapping), encoding="utf-8")
    except OSError as exc:
        st.warning(f"脱敏没能写回（{exc}）。这份导出**仍是原文**，请自己处理再发出去。")
        return {"count": 0, "mapping_path": "", "failed": True}
    return {"count": result.count, "mapping_path": str(mapping_path)}


@st.dialog("导出完成")
def _export_done_dialog(info: dict[str, object]) -> None:
    path = Path(str(info["path"]))
    st.success(f"已生成：{info['filename']}")
    redacted = info.get("redacted") if isinstance(info.get("redacted"), dict) else None
    count = int(redacted.get("count", 0)) if redacted else 0
    # 窄栏 + 长列表：标签窄、值宽，让「包含」自己换行，不要挤成竖排单字
    st.markdown(
        '<div class="cf-dlg-facts">'
        f'<div class="k">待核实</div><div class="v alert">{c.esc(info["pending"])} 条</div>'
        f'<div class="k">总主张</div><div class="v">{c.esc(info["total"])} 条</div>'
        f'<div class="k">各块版本</div><div class="v">{c.esc(info["versions"])}</div>'
        f'<div class="k">包含</div><div class="v">{c.esc(info["parts"])}</div>'
        f'<div class="k">脱敏</div><div class="v">{_redact_text(redacted)}</div>'
        "</div>",
        unsafe_allow_html=True,
    )
    st.markdown('<div class="cf-flabel">文件位置</div>', unsafe_allow_html=True)
    st.code(str(path), language="text")
    mapping_path = str(redacted.get("mapping_path") or "") if redacted else ""
    if mapping_path:
        st.caption(f"反查表：{mapping_path}（别和文件一起发出去）")

    left, right = st.columns(2)
    if left.button("📂 打开所在文件夹", key="cf_dlg_open_folder", width="stretch"):
        _open_in_explorer(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        data = b""
        st.warning(f"读不回这个文件（{exc}），下载按钮先不显示。文件夹里那份是真的。")
    if data:
        right.download_button(
            "⬇️ 下载这份 Markdown",
            data=data,
            file_name=path.name,
            mime="text/markdown",
            key="cf_dlg_download",
            width="stretch",
        )
    if st.button("关闭", key="cf_dlg_close", width="stretch"):
        st.rerun()


def _summary_block(repo, project_id: str) -> int:
    """§01：内容一览 + 待核实合计。返回待核实总数。"""
    rows = review_summary(repo, project_id)
    with c.plate("01", "导出内容", f"{len(rows)} 份内容"):
        if not rows:
            c.note("这个项目还没有任何内容可导出。先在 ③ 页生成一版，再回来。")
            return 0
        pending_total = sum(r.pending for r in rows)
        c.table(
            ["内容", "标题", "待核实", "已人工确认", "已驳回", "总主张", "状态"],
            [
                [
                    f"{TYPE_ZH.get(r.content_type, r.content_type)} v{r.version}",
                    r.title,
                    str(r.pending),
                    str(r.confirmed),
                    str(r.rejected),
                    str(r.total),
                    "仍有待核实" if not r.all_reviewed else "全部过审",
                ]
                for r in rows
            ],
        )
        if pending_total:
            c.note(
                f"全部版本合计还有 {pending_total} 条待核实主张（导出文件只统计所选版本）。"
                "其中落在导出内容里的主张会原样列进第 6 节「待核实清单」——"
                "系统不会替你把它标成已确认，这是刻意设计。",
                bold="待核实",
            )
        else:
            c.hint("全部主张均已人工处理，第 6 节会写「本版无待核实项」。")
    return pending_total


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
        c.hint(f"{label}：还没生成过")
        return None
    return st.selectbox(
        label,
        options=[None, *versions],
        index=0,
        format_func=lambda v: "最新" if v is None else f"v{v}",
        key=f"cf_export_ver_{key}",
        help="选「最新」就跟着最新一版走；选具体版本用于回滚导出（比如上周发过的 v2）。",
    )


def _last_export_block(info: dict[str, object]) -> None:
    """上一次导出的常驻入口：弹窗关掉、页面刷新之后仍能下载/打开文件夹。

    弹窗是一次性的（st.dialog + pop），但"刚导出的文件"不该跟着弹窗一起消失——
    文件已经写在磁盘上，人却找不到下载按钮，只能重导一遍。
    """
    path = Path(str(info["path"]))
    with c.plate("04", "最近一次导出", str(info["filename"])):
        redacted = info.get("redacted") if isinstance(info.get("redacted"), dict) else None
        c.hint(
            f"待核实 {info['pending']} 条 / 共 {info['total']} 条主张 · "
            f"{info['versions']} · 脱敏：{_redact_text(redacted)}"
        )
        st.code(str(path), language="text")
        left, right = st.columns([1, 1])
        try:
            data = path.read_bytes()
        except OSError as exc:
            data = b""
            left.warning(f"读不回这个文件（{exc}）；磁盘上那份还在，可点「打开文件夹」。")
        if data:
            left.download_button(
                "⬇️ 下载这份 Markdown",
                data=data,
                file_name=path.name,
                mime="text/markdown",
                key="cf_last_export_download",
                width="stretch",
            )
        if right.button("📂 打开所在文件夹", key="cf_last_export_folder", width="stretch"):
            _open_in_explorer(path)
        if st.button("不再显示这个入口", key="cf_last_export_clear"):
            st.session_state.pop(SESSION_LAST_EXPORT, None)
            st.rerun()


def _vault_block(info: dict[str, object]) -> None:
    """把刚导出的文件打成一个口令保护的 .vault。

    这一步只处理「已经落在磁盘上的导出物」，不碰数据库：加密的是交付物本身，
    所以没有迁移风险，也不需要重建索引。
    """
    path = Path(str(info["path"]))
    redacted = info.get("redacted") if isinstance(info.get("redacted"), dict) else None
    with c.plate("05", "加密存档", "口令不落盘 · 忘了就打不开"):
        c.hint(
            "把这份导出（含脱敏反查表）打包成 .vault：文件在磁盘上是密文，"
            "只有口令能打开。口令只存在这一次的输入里，不写配置、不进日志。"
        )
        with st.form("cf_vault_form", clear_on_submit=False):
            passphrase = st.text_input(
                "给这份存档设个口令（至少 8 位）",
                type="password",
                key="cf_vault_pass",
                help="建议用一句你能记住的话。忘了没有找回通道——这正是不泄露的前提。",
            )
            submitted = st.form_submit_button("打包并加密", width="stretch")
        if submitted:
            files = vault_service.collect_export_files([path])
            mapping = str((redacted or {}).get("mapping_path") or "")
            if mapping:
                files.update(vault_service.collect_export_files([Path(mapping)]))
            if not files:
                st.error("磁盘上找不到这份导出文件，没法打包。请先重新导出一次。")
            else:
                try:
                    blob = vault_service.build_vault(files, passphrase)
                except vault_service.VaultError as exc:
                    st.error(str(exc))
                else:
                    st.session_state["cf_vault_blob"] = {
                        "name": f"{path.stem}.vault",
                        "data": blob,
                        "files": len(files),
                        "size": len(blob),
                    }
                    st.session_state.pop("cf_vault_opened", None)

        packed = st.session_state.get("cf_vault_blob")
        if isinstance(packed, dict) and packed.get("data"):
            st.success(
                f"已加密：{packed['files']} 个文件 → {packed['name']}（{int(packed['size']) // 1024} KB）"
            )
            st.download_button(
                "⬇️ 下载加密存档",
                data=bytes(packed["data"]),
                file_name=str(packed["name"]),
                mime="application/octet-stream",
                key="cf_vault_download",
                width="stretch",
            )

        with st.expander("打开一个 .vault 看看里面有什么", expanded=False):
            upload = st.file_uploader(
                "选择 .vault 文件", type=["vault"], key="cf_vault_upload"
            )
            open_pass = st.text_input("口令", type="password", key="cf_vault_open_pass")
            if st.button("解密并列出内容", key="cf_vault_open"):
                if upload is None:
                    st.error("先选一个 .vault 文件。")
                else:
                    try:
                        restored = vault_service.open_vault(upload.getvalue(), open_pass)
                    except vault_service.VaultError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["cf_vault_opened"] = restored
            opened = st.session_state.get("cf_vault_opened")
            if isinstance(opened, dict) and opened:
                st.caption(f"解开 {len(opened)} 个文件：")
                for name in sorted(opened):
                    st.download_button(
                        f"⬇️ {name}",
                        data=opened[name],
                        file_name=name,
                        key=f"cf_vault_file_{name}",
                        width="stretch",
                    )


def _export_tab(repo, project_id: str, settings: Settings) -> None:
    pending_total = _summary_block(repo, project_id)

    strategy_versions, content_versions = _version_options(repo, project_id)

    with c.plate("02", "导出设置", "六块可选 · 待核实清单固定"):
        # 部件勾选与版本下拉留在表单外：选完立刻生效，预览能马上跟着变。
        # 只有"导出到哪个文件夹"这种文本输入必须放进 st.form（约束 8）。
        st.markdown('<div class="cf-flabel">导出哪些部件</div>', unsafe_allow_html=True)
        # 「待核实清单」永远附带，不放进可勾选项——否则用户能把底线关掉。
        selectable_parts = [
            part for part in export_service.PARTS if part != export_service.PART_PENDING
        ]
        parts = st.multiselect(
            "导出哪些部分",
            options=selectable_parts,
            default=selectable_parts,
            format_func=lambda part: export_service.PARTS_ZH.get(part, part),
            key="cf_export_parts",
            help="章节号是固定的（2 脚本 / 3 口播 / 4 社交 / 5 来源 / 6 待核实 / 7 审核 / 8 说明），"
            "少勾一类就空着，方便不同项目横向比对。第 6 节「待核实清单」固定附带，不能取消。",
        )
        st.markdown('<div class="cf-flabel">每一块用哪一版</div>', unsafe_allow_html=True)
        col1, col2, col3, col4 = st.columns(4)
        with col1:
            strategy_version = _version_picker(
                "传播策略",
                export_service.PART_STRATEGY,
                parts,
                strategy_versions,
                "strategy",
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

        # 把「这一次到底会带出多少条待核实」算出来直接说清楚：
        # §01 是全部版本合计，这里只算勾选的部件与版本，两者不能混着读（F-12）。
        preview_doc = None
        try:
            preview_doc = export_service.build_markdown(
                project_id,
                repo=repo,
                parts=frozenset(parts),
                strategy_version=strategy_version,
                video_version=video_version,
                copy_version=copy_version,
                post_version=post_version,
            )
        except ServiceError as exc:
            st.caption(f"按当前勾选还算不出这次导出：{exc.message_zh}")
        if preview_doc is not None:
            st.caption(
                f"这一次会带出 {preview_doc.pending_count} 条待核实 / "
                f"共 {preview_doc.total_claim_count} 条主张；第 6 节「待核实清单」固定附带。"
            )

        with st.form("cf_export_form", clear_on_submit=False, border=False):
            export_dir_text = st.text_input(
                "导出到哪个文件夹",
                value=str(settings.export_dir),
                key="cf_export_dir",
                help=(
                    "默认在项目的 exports/ 里。也可以填用户目录下的文件夹"
                    "（例如 桌面\\交付\\CreatorFlow），不存在会自动创建。"
                    "项目目录与用户目录之外的位置会被拒绝，避免误写到系统盘。"
                ),
            )
            clicked = st.form_submit_button(
                "生成 Markdown 导出", type="primary", width="stretch"
            )
        c.hint(
            "不复选任何部件会直接拒绝——空文件没有意义。"
            "「待核实清单」（第 6 节）固定附带，不能取消。"
            "文件名形如 `prj_xxx_20261029-1233_s1-v1-c1-p1.md`。"
        )

    if clicked:
        if not parts:
            st.warning("一个部件都没勾，先勾至少一块再导出。")
        else:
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
                redacted = _apply_redaction(result.path) if security_panel.redact_enabled() else None
                info = {
                    "project_id": project_id,
                    "path": str(result.path),
                    "filename": result.filename,
                    "pending": result.doc.pending_count,
                    "total": result.doc.total_claim_count,
                    "redacted": redacted,
                    "versions": " · ".join(
                        f"{name} {('v' + str(ver)) if ver else '未生成'}"
                        for name, ver in (
                            ("策略", result.doc.strategy_version),
                            ("脚本", result.doc.video_version),
                            ("口播", result.doc.copy_version),
                            ("文案", result.doc.post_version),
                        )
                    ),
                    "parts": "、".join(
                        export_service.PARTS_ZH.get(p, p) for p in result.doc.parts
                    )
                    or "（空）",
                }
                st.session_state[SESSION_EXPORT_DONE] = info
                st.session_state[SESSION_LAST_EXPORT] = info
                st.rerun()

    with c.plate("03", "导出前先看一眼", "跟着上面的勾选变"):
        with st.expander("展开预览（约等于最终文件）", expanded=False):
            if preview_doc is None:
                st.caption("当前勾选还组不出一份文件：先把版本选全，或至少勾一块内容。")
            else:
                c.hint(
                    f"约 {len(preview_doc.markdown)} 字符 · 待核实 {preview_doc.pending_count} 条 / "
                    f"共 {preview_doc.total_claim_count} 条主张"
                )
                st.code(preview_doc.markdown, language="markdown")
        if not pending_total:
            c.hint("这一份导出不带任何待核实标记：所有主张都有人处理过了。")

    last = st.session_state.get(SESSION_LAST_EXPORT)
    # 换项目后不要把上一个项目的导出入口挂在当前项目下。
    if isinstance(last, dict) and last.get("project_id") in (None, project_id):
        _last_export_block(last)
        _vault_block(last)


def _history_tab(repo, project_id: str) -> None:
    records = repo.list_exports(project_id)
    with c.plate("04", "导出记录", f"{len(records)} 次"):
        if not records:
            c.note("还没有导出记录。第一次导出后，这里会留下文件名与 sha256 前 12 位。")
        else:
            c.table(
                ["时间", "文件", "各块版本", "待核实", "总主张", "sha256"],
                [
                    [
                        f"{local_time(r.created_at):%m-%d %H:%M}",
                        r.file_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1],
                        (
                            f"s{r.strategy_version or '-'}/v{r.video_version or '-'}"
                            f"/c{r.copy_version or '-'}/p{r.post_version or '-'}"
                        ),
                        str(r.pending_claim_count),
                        str(r.total_claim_count),
                        r.file_sha256[:12],
                    ]
                    for r in records
                ],
            )
            if st.button("📂 打开最近一次导出的文件夹", key="cf_open_last_export", width="stretch"):
                _open_in_explorer(Path(records[0].file_path))

    events = repo.list_events(project_id, limit=100)
    with c.plate("05", "操作时间线", f"最近 {len(events)} 条"):
        if not events:
            c.note("还没有操作记录。确认或驳回一条主张、导出一次，都会记在这里。")
            return
        c.table(
            ["时间", "动作", "对象", "状态变化", "操作者", "备注"],
            [
                [
                    f"{local_time(e.created_at):%m-%d %H:%M}",
                    e.action,
                    f"{e.target_type} v{e.target_version or '-'}",
                    (f"{e.before_status} → {e.after_status}" if e.after_status else "—"),
                    f"{e.actor_type}（{e.actor_label}）",
                    e.note,
                ]
                for e in events
            ],
        )


def render(settings: Settings) -> None:
    repo = get_repo(settings)
    project_id, project = require_project(repo)
    records = repo.list_exports(project_id) if project_id else []
    rows = review_summary(repo, project_id) if project_id else []
    pending_total = sum(r.pending for r in rows)

    c.page_header(
        "导出与历史",
        "带风险的导出：正文 + 待核实清单 + 审核记录。审核没做完也能导出，但风险跟着文件走。",
        eyebrow=f"CREATORFLOW · ④ 导出与历史 · V{VERSION}",
        readout=[
            ("待核实", f"!{pending_total}"),
            ("内容", f"{len(rows)} 份"),
            ("导出记录", f"{len(records)} 次"),
        ],
        page_key="export",
    )
    mode_banner(settings)

    if not project:
        c.empty(
            "还没有可以导出的项目",
            "先去「① 项目与资料」新建项目或载入一个演示示例，再回来导出。",
        )
        c.next_step("回 ① 项目与资料 建项目、加资料", "有了内容才有东西可导出")
        footer(settings, VERSION, page="EXPORT")
        return

    c.hint(f"当前项目：{project.name}")

    export_tab, history_tab = st.tabs(["导出", "历史与审核记录"])
    with export_tab:
        _export_tab(repo, project_id, settings)
    with history_tab:
        _history_tab(repo, project_id)

    if records:
        c.next_step("这一步走完了；改完内容再回来导一版", "每次导出都会记进上面的历史表")
    else:
        c.next_step("勾部件、选版本，按下「生成 Markdown 导出」", "待核实清单会跟着文件一起走，不会消失")
    footer(settings, VERSION, page="EXPORT")

    done = st.session_state.pop(SESSION_EXPORT_DONE, None)
    if isinstance(done, dict):
        _export_done_dialog(done)
