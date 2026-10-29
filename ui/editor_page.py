"""页面 ③ 内容编辑与审核（本项目的核心页）。

左边改正文，右边逐条过事实性主张。
关键规矩：**只有人能把一条主张标成「已人工确认」**——模型做不到，
因为这个字段根本不在模型能看到的 JSON schema 里；就算它硬塞，Pydantic 也会拒。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from core.llm_io import SHOT_SIZES
from core.schemas import as_dict
from core.workflow import _TC_RE
from core.enums import ContentType, ReviewStatus
from services.content_service import generate_content
from services.errors import ServiceError
from services.review_service import (
    HumanConfirmationRequired,
    ReviewError,
    edit_content,
    mark_claim,
)
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"

TYPE_LABEL = {
    ContentType.short_video_script: "短视频脚本",
    ContentType.video_copy: "视频文案（口播稿）",
    ContentType.social_post: "社交文案",
}

STATUS_LABEL = {
    ReviewStatus.needs_review: "待核实",
    ReviewStatus.human_confirmed: "已人工确认",
    ReviewStatus.rejected: "已驳回",
}

STATUS_ICON = {
    ReviewStatus.needs_review: "🟡",
    ReviewStatus.human_confirmed: "🟢",
    ReviewStatus.rejected: "🔴",
}


def _generate(
    repo,
    llm,
    project_id: str,
    content_type: ContentType,
    *,
    script_id: str | None = None,
    source_ids: list[str] | None = None,
    strategy_id: str | None = None,
    user_note: str = "",
):
    """跑一次生成，把"进行中 / 成功 / 失败"三种状态都收在一个 st.status 里。

    踩过的坑：原来用 `with st.spinner(...)` 包住 try，失败分支里 `st.stop()`，
    结果 st.stop() 抛的异常让 spinner 的收尾没跑完，页面上一直停在"正在生成……"。
    现在改成显式 status.update(state=...)，任何分支都会把状态改掉。
    """
    with st.status("正在生成……", expanded=False) as status:
        try:
            run = generate_content(
                project_id,
                content_type,
                repo=repo,
                llm=llm,
                script_id=script_id,
                source_ids=source_ids,
                strategy_id=strategy_id,
                user_note=user_note,
            )
        except ServiceError as exc:
            status.update(label=f"生成失败：{exc.message_zh}", state="error")
            st.error(f"生成失败：{exc.message_zh}")
            if exc.error_class:
                st.caption(f"错误类型：`{exc.error_class}`")
            return None, exc
        except Exception as exc:  # noqa: BLE001 - 兜底也要把状态改掉
            status.update(label=f"生成失败：{type(exc).__name__}: {exc}", state="error")
            st.error(f"生成失败：{type(exc).__name__}: {exc}")
            return None, exc
        status.update(
            label=f"已生成 v{run.content.version}（{len(run.claims)} 条主张待核实）",
            state="complete",
        )
    return run, None


_SHOT_COLUMNS = ["镜号", "时间码", "景别", "画面", "口播", "音效/BGM", "屏幕文字", "时长(s)"]


def _shots_to_rows(content) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for shot in (content.structured_sections or {}).get("shots") or []:
        data = as_dict(shot)
        rows.append(
            {
                "镜号": data.get("no", ""),
                "时间码": data.get("timecode", "") or "",
                "景别": data.get("shot_size", "") or "",
                "画面": data.get("visual", ""),
                "口播": data.get("vo", ""),
                "音效/BGM": data.get("audio", "") or "",
                "屏幕文字": data.get("on_screen", "") or "",
                "时长(s)": float(data.get("duration_s", 5) or 5),
            }
        )
    return rows


def _rows_to_shots(rows: list[dict[str, object]]) -> tuple[list[dict[str, object]], str]:
    """把编辑后的表格转回 shots，并按预设的硬约束逐行校验。返回 (shots, 错误说明)。"""
    shots: list[dict[str, object]] = []
    for index, row in enumerate(rows, start=1):
        timecode = str(row.get("时间码", "") or "").strip()
        shot_size = str(row.get("景别", "") or "").strip()
        visual = str(row.get("画面", "") or "").strip()
        vo = str(row.get("口播", "") or "").strip()
        audio = str(row.get("音效/BGM", "") or "").strip()
        on_screen = str(row.get("屏幕文字", "") or "").strip()
        try:
            duration = float(row.get("时长(s)", 5) or 5)
        except (TypeError, ValueError):
            return [], f"第 {index} 行的时长不是数字"
        if not _TC_RE.match(timecode):
            return [], f"第 {index} 行的时间码「{timecode}」不合规，要写成 00:00-00:05"
        if shot_size not in SHOT_SIZES:
            return [], f"第 {index} 行的景别「{shot_size}」不合规，只能取 {'/'.join(SHOT_SIZES)}"
        if not visual:
            return [], f"第 {index} 行的画面是空的"
        if not audio:
            return [], f"第 {index} 行缺少音效 / BGM"
        if len(vo) > 18:
            return [], f"第 {index} 行的口播有 {len(vo)} 字，单句上限 18 字"
        if not 0.5 <= duration <= 60:
            return [], f"第 {index} 行的时长 {duration} 超出范围"
        shots.append(
            {
                "no": index,
                "timecode": timecode,
                "shot_size": shot_size,
                "visual": visual,
                "vo": vo,
                "audio": audio,
                "on_screen": on_screen,
                "duration_s": duration,
            }
        )
    return shots, ""


def _shots_table(repo, content) -> None:
    """分镜可编辑：改完（含增删行）保存会生成新版本，旧版本仍可回看。"""
    shots = (content.structured_sections or {}).get("shots") or []
    if content.content_type is not ContentType.short_video_script or not shots:
        return

    st.markdown("**分镜（可直接改，改完保存为新版本）**")
    edited = st.data_editor(
        _shots_to_rows(content),
        num_rows="dynamic",
        width="stretch",
        hide_index=True,
        key=f"cf_shots_editor_{content.id}",
        column_config={
            "镜号": st.column_config.NumberColumn(disabled=True, width="small"),
            "景别": st.column_config.SelectboxColumn(options=list(SHOT_SIZES), width="small"),
            "时长(s)": st.column_config.NumberColumn(min_value=0.5, max_value=60.0, step=0.5, format="%.1f"),
            "画面": st.column_config.TextColumn(width="large"),
            "口播": st.column_config.TextColumn(width="medium"),
        },
    )
    col_note, col_save = st.columns([3, 1])
    note = col_note.text_input(
        "这次改了什么（分镜）",
        key=f"cf_shot_note_{content.id}",
        placeholder="例如：把镜 3 换成室内、镜 7 补一句价格",
    )
    if col_save.button("保存分镜为新版本", key=f"cf_save_shots_{content.id}"):
        rows = edited.to_dict("records") if hasattr(edited, "to_dict") else []
        shots_new, error = _rows_to_shots(rows)
        if error:
            st.error(error)
        else:
            try:
                result = edit_content(
                    content.id,
                    repo=repo,
                    body=content.body,
                    structured_sections={"shots": shots_new},
                    note=note or "调整分镜",
                )
            except (ReviewError, HumanConfirmationRequired) as exc:
                st.error(exc.message_zh)
            else:
                st.success(f"分镜已保存为 v{result.content.version}")
                st.rerun()


def _claim_row(repo, claim) -> None:
    status = claim.review_status
    with st.container(border=True):
        head, actions = st.columns([3, 2])
        with head:
            st.markdown(f"{STATUS_ICON[status]} **{claim.seq}. {claim.text}**")
            bits = [f"`{STATUS_LABEL[status]}`"]
            if claim.claim_kind != "factual":
                bits.append(f"类型 `{claim.claim_kind}`")
            if claim.validated_source_ids:
                bits.append("来源 " + "、".join(f"`{s}`" for s in claim.validated_source_ids))
            else:
                bits.append("**无有效来源**")
            st.caption(" · ".join(bits))
            if claim.candidate_source_ids and not claim.validated_source_ids:
                st.caption("候选来源（未通过校验）：" + "、".join(claim.candidate_source_ids))
            if claim.evidence_text:
                st.caption(f"依据：{claim.evidence_text}")
            if claim.reviewer_note:
                st.caption(f"审核备注：{claim.reviewer_note}")

        with actions:
            note = st.text_input(
                "审核备注", key=f"note_{claim.id}", placeholder="为什么这样判断", label_visibility="collapsed"
            )
            col_ok, col_no = st.columns(2)
            if col_ok.button("✅ 确认无误", key=f"ok_{claim.id}"):
                _mark(repo, claim.id, ReviewStatus.human_confirmed, note)
            if col_no.button("🚫 驳回", key=f"no_{claim.id}"):
                _mark(repo, claim.id, ReviewStatus.rejected, note)


def _mark(repo, claim_id: str, status: ReviewStatus, note: str) -> None:
    try:
        mark_claim(claim_id, status, repo=repo, note=note)
    except HumanConfirmationRequired as exc:  # 理论上 UI 里不会发生；写清楚兜底
        st.error(exc.message_zh)
        return
    except ReviewError as exc:
        st.warning(exc.message_zh)
        return
    st.rerun()


def _render_content(repo, llm, project_id: str, content) -> None:
    st.markdown(f"#### {content.title}")
    st.caption(
        f"v{content.version} · {TYPE_LABEL.get(content.content_type, content.content_type)} · "
        f"{content.created_at:%Y-%m-%d %H:%M}"
    )

    issues = repo.list_issues(content.id)
    if issues:
        st.warning(
            "校验发现的问题（正文未被自动改写，请你决定怎么改）："
        )
        for issue in issues:
            target = issue.claim_id or "全文"
            st.markdown(f"- `{issue.code}` · {target}：{issue.detail or '—'}")

    left, right = st.columns([3, 2])
    with left:
        with st.form(f"edit_{content.id}"):
            body = st.text_area("正文（改完点保存，会产生新版本）", value=content.body, height=320)
            note = st.text_input("这次改了什么", placeholder="例如：删掉没有来源的那句")
            saved = st.form_submit_button("保存为新版本")
        if saved:
            try:
                result = edit_content(content.id, repo=repo, body=body, note=note)
            except (ReviewError, HumanConfirmationRequired) as exc:
                st.error(exc.message_zh)
            else:
                st.success(f"已保存为 v{result.content.version}")
                st.rerun()
        _shots_table(repo, content)

        if content.content_type is ContentType.short_video_script:
            # 口播稿是脚本的下游产物：按钮就贴在分镜下面，看到脚本就能顺手生成，
            # 而且明确"按这一版分镜"——换一版脚本，口播稿的段数与镜号才对得上。
            copies = [
                item
                for item in repo.list_contents(project_id)
                if item.content_type is ContentType.video_copy
            ]
            st.divider()
            st.markdown("**配套口播文案**")
            if copies:
                latest_copy = max(copies, key=lambda item: item.version)
                st.caption(f"已生成口播文案 v{latest_copy.version}（切到「视频文案（口播稿）」逐条审核）")
            label = "按这一版分镜重新生成口播文案" if copies else "按这一版分镜生成口播文案"
            if st.button(label, key=f"cf_copy_from_{content.id}", type="primary"):
                run, error = _generate(
                    repo, llm, project_id, ContentType.video_copy, script_id=content.id
                )
                if run is not None:
                    st.success(
                        f"已生成口播文案 v{run.content.version}："
                        f"{len(run.content.structured_sections.get('segments') or [])} 段，"
                        "与这一版分镜逐镜对应。"
                    )
                    st.rerun()

    with right:
        claims = repo.claims_for_content(content.id)
        counts = {"待核实": 0, "已人工确认": 0, "已驳回": 0}
        for claim in claims:
            counts[STATUS_LABEL[claim.review_status]] += 1
        st.markdown(
            f"#### 事实性主张（{len(claims)}）\n"
            f"🟡 待核实 {counts['待核实']} · 🟢 已确认 {counts['已人工确认']} · "
            f"🔴 已驳回 {counts['已驳回']}"
        )
        if counts["待核实"] == 0 and claims:
            st.success("本篇所有主张都已人工过一遍。导出时可标注为已全部审核。")
        for claim in claims:
            _claim_row(repo, claim)

    with st.expander("操作时间线（谁、什么时候、把什么改成了什么）"):
        events = [e for e in repo.list_events(content.project_id, limit=50)]
        if not events:
            st.caption("还没有操作记录。")
        for event in events:
            st.markdown(
                f"- `{event.created_at:%m-%d %H:%M}` **{event.action}** · "
                f"{event.target_type} `{event.target_id[-8:]}` · 操作者 {event.actor_type}"
                + (f" · {event.before_status}→{event.after_status}" if event.after_status else "")
                + (f" · 备注：{event.note}" if event.note else "")
            )


def render(settings: Settings) -> None:
    page_header(
        "内容编辑与审核",
        "三类内容：短视频脚本、配套口播文案、社交文案。正文可改；每条事实性主张都要能指回一条资料",
        icon="③",
    )
    mode_banner(settings)
    repo = get_repo(settings)
    llm = get_llm(settings)

    project_id, project = require_project(repo)
    if not project:
        st.info("请先在「① 项目与资料」里新建项目或载入一个演示示例。")
        footer(settings, VERSION)
        return

    st.caption(f"当前项目：**{project.name}**")

    sources_all = repo.list_sources(project_id)
    strategies = repo.list_strategies(project_id)
    with st.expander("⚙️ 生成设置（参考哪些资料、哪一版策略、你自己的想法）", expanded=False):
        st.caption(
            "不选资料等于全部；模型只会看到你勾选的资料，也只会引用它们。"
            "「我的想法」会原样进提示词，优先级高于策略，但不能违反资料里的事实。"
        )
        picked_sources: list[str] = []
        if sources_all:
            picked_sources = st.multiselect(
                "这次参考哪些资料",
                options=[item.source_id for item in sources_all],
                default=[item.source_id for item in sources_all],
                format_func=lambda sid: next(
                    (f"{sid} · {item.title[:24]}" for item in sources_all if item.source_id == sid), sid
                ),
                key=f"cf_gen_sources_{project_id}",
            )
        else:
            st.warning("这个项目还没有资料，生成出来的内容会全部标为待核实。")

        strategy_choice: str | None = None
        if strategies:
            options = [item.version for item in strategies]
            picked = st.selectbox(
                "参考哪一版策略",
                options,
                index=0,
                format_func=lambda v: f"v{v}（最新）" if v == options[0] else f"v{v}",
                key=f"cf_gen_strategy_{project_id}",
            )
            strategy_choice = next(item.id for item in strategies if item.version == picked)
        else:
            st.caption("还没有策略：先到「② 策略工作台」生成一版，生成内容时会自动参考最新策略。")

        user_note = st.text_area(
            "我的想法 / 要求（可留空）",
            key=f"cf_gen_note_{project_id}",
            height=90,
            placeholder="例如：开头要提到价格；不要用「宝子们」这种称呼；结尾引导到店体验。",
        )

    content_type = st.radio(
        "内容类型",
        list(ContentType),
        format_func=lambda t: TYPE_LABEL[t],
        horizontal=True,
        key=f"cf_content_type_{project_id}",
    )


    contents = [c for c in repo.list_contents(project_id) if c.content_type == content_type]

    if not contents:
        st.info(
            f"这个项目还没有{TYPE_LABEL[content_type]}。生成一版开始审核——"
            "生成的内容里每条事实性主张都会默认是「待核实」。"
        )
        if st.button("生成内容", type="primary"):
            run, error = _generate(
                repo,
                llm,
                project_id,
                content_type,
                source_ids=picked_sources or None,
                strategy_id=strategy_choice,
                user_note=user_note,
            )
            if run is not None:
                st.rerun()
        footer(settings, VERSION)
        return

    versions = {c.version: c for c in contents}
    latest = max(versions)
    chosen = st.selectbox(
        "版本", sorted(versions, reverse=True), index=0, format_func=lambda v: f"v{v} · {versions[v].title}"
    )
    content = versions[chosen]

    col_gen, col_note = st.columns([1, 3])
    if col_gen.button("再生成一版", help="新版本会重新走一遍生成与校验"):
        run, error = _generate(
            repo,
            llm,
            project_id,
            content_type,
            source_ids=picked_sources or None,
            strategy_id=strategy_choice,
            user_note=user_note,
        )
        if run is not None:
            st.rerun()
    col_note.caption(
        "提醒：模型给的 JSON 里没有「审核状态」这个字段，所以它无法把自己写的标成已确认。"
    )

    st.divider()
    _render_content(repo, llm, project_id, content)
    footer(settings, VERSION)
