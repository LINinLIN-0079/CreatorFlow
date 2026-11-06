"""③ 内容编辑与审核 —— 方向 D「案卷」重写。
本次改动：① 页头带读数带（待核实条数 / 主张总数 / 当前版本），待核实的数字用氧化红；
          ② 生成设置从折叠区提到面板 01（资料 / 策略 / 我的想法），生成按钮与类型选择同一行；
          ③ 主张卡改成「序号 + 正文 + 状态章 + 来源章」，逐条审、印章动效只在真改动时播一次。
"""

from __future__ import annotations

import streamlit as st

from config.logging_conf import get_logger
from config.settings import Settings
from core.enums import ClaimKind, ContentType, ReviewStatus
from core.ids import local_time
from core.llm_io import SHOT_SIZES
from core.schemas import as_dict
from core.workflow import VO_SENTENCE_MAX, _TC_RE, vo_sentence_errors
from services.content_service import generate_content
from services.errors import ServiceError
from services.export_service import ACTION_ZH, ACTOR_ZH, STATUS_ZH, TARGET_ZH
from services.review_service import (
    HumanConfirmationRequired,
    ReviewError,
    edit_content,
    mark_claim,
)
from ui import components as c
from ui import graph_view
from ui.common import footer, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"

# 保存新版本后要切过去的版本号：先寄存，下一轮建控件之前再写 widget key。
SESSION_PENDING_VERSION = "cf_pending_content_version"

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

KIND_ZH = {
    ClaimKind.factual: "事实",
    ClaimKind.inference: "推断",
    ClaimKind.missing_info: "缺资料",
}

STATUS_CHIP = {
    ReviewStatus.needs_review: ("warn", "待核实"),
    ReviewStatus.human_confirmed: ("ok", "已人工确认"),
    ReviewStatus.rejected: ("bad", "已驳回"),
}

MARK_KIND = {
    ReviewStatus.human_confirmed: "ok",
    ReviewStatus.rejected: "no",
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
            st.session_state["cf_mood"] = "sad"
            status.update(label=f"生成失败：{exc.message_zh}", state="error")
            # 失败也要有动效：st.error 那条框自己会抖一下（CSS 里按 stAlertContentError 挂的）
            st.error(f"生成失败：{exc.message_zh}")
            if exc.error_class:
                st.caption(f"错误类型：`{exc.error_class}`")
            return None, exc
        except Exception as exc:  # noqa: BLE001 - 兜底也要把状态改掉，并留下日志
            # 不是静默吞：异常原文同时进页面和日志，方便复现。
            get_logger().exception("生成内容时出现未预期异常")
            st.session_state["cf_mood"] = "sad"
            status.update(label=f"生成失败：{type(exc).__name__}: {exc}", state="error")
            st.error(f"生成失败：{type(exc).__name__}: {exc}")
            return None, exc
        st.session_state["cf_mood"] = "happy"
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
        long_sentences = vo_sentence_errors(vo)
        if long_sentences:
            return [], (
                f"第 {index} 行的口播有一句 {len(long_sentences[0])} 字，"
                f"单句上限 {VO_SENTENCE_MAX} 字；在这一句里加个标点就能拆开"
            )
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

    st.markdown('<div class="cf-flabel">分镜 SHOTS　可直接改，改完存成新版本</div>', unsafe_allow_html=True)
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
    col_note, col_save = st.columns([3, 1], vertical_alignment="bottom")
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
    """一条主张：左边是它说了什么、凭什么；右边只能由人按下确认或驳回。"""
    status = claim.review_status
    kind, label = STATUS_CHIP[status]
    with st.container(border=True):
        head, actions = st.columns([3, 2], vertical_alignment="top")
        with head:
            # 刚被改过的那一条，播一次盖章或划掉；其余时候什么都不播。
            mark = c.take_mark(claim.id)
            text_cls = "cf-cl-text" + (" cf-strike on" if mark == "no" else "")
            stamp = '<span class="cf-stamp on ok">已人工确认</span>' if mark == "ok" else ""
            st.markdown(
                f'<div class="cf-cl"><span class="no">{claim.seq:02d}</span>'
                f'<span class="{text_cls}">{c.esc(claim.text)}</span>{stamp}</div>',
                unsafe_allow_html=True,
            )
            chips = [c.chip(label, kind)]
            if claim.claim_kind != ClaimKind.factual:
                chips.append(c.chip(KIND_ZH.get(claim.claim_kind, str(claim.claim_kind))))
            if claim.validated_source_ids:
                chips.append(c.chip("来源 " + "、".join(claim.validated_source_ids)))
            else:
                chips.append(c.chip("无有效来源", "bad"))
            st.markdown(f'<div class="cf-chips">{"".join(chips)}</div>', unsafe_allow_html=True)
            if claim.candidate_source_ids and not claim.validated_source_ids:
                st.caption("候选来源（未通过校验，不能当依据）：" + "、".join(claim.candidate_source_ids))
            if claim.evidence_text:
                st.caption(f"依据：{claim.evidence_text}")
            if claim.reviewer_note:
                st.caption(f"审核备注：{claim.reviewer_note}")

        with actions:
            note = st.text_input(
                "审核备注",
                key=f"note_{claim.id}",
                placeholder="为什么这样判断",
            )
            col_ok, col_no = st.columns(2)
            # F-07：没有已核实来源的主张不给「确认」入口（服务层还会再硬拦一次）；
            # 「缺资料」类主张本来就是要人确认缺口的，放行；驳回永远可用。
            blocked = (
                claim.claim_kind != ClaimKind.missing_info
                and not claim.validated_source_ids
            )
            if col_ok.button("✅ 确认无误", key=f"ok_{claim.id}", disabled=blocked):
                _mark(repo, claim.id, ReviewStatus.human_confirmed, note)
            if col_no.button("🚫 驳回", key=f"no_{claim.id}"):
                _mark(repo, claim.id, ReviewStatus.rejected, note)
            if blocked:
                if claim.review_status is ReviewStatus.human_confirmed:
                    # 历史数据：当年确认过，后来来源被移除（F-05 之前留下的）。
                    # 服务层是幂等放行，这里只解释按钮为什么灰着，别让人误以为状态丢了。
                    st.caption(
                        "这条已人工确认，但支持它的来源后来被移除了。"
                        "要重新确认得先补回来源；驳回不需要来源。"
                    )
                else:
                    st.caption("还不能确认：这条主张没有已核实的来源，先补来源或驳回。")


def _mark(repo, claim_id: str, status: ReviewStatus, note: str) -> None:
    try:
        mark_claim(claim_id, status, repo=repo, note=note)
    except HumanConfirmationRequired as exc:  # 理论上 UI 里不会发生；写清楚兜底
        st.error(exc.message_zh)
        return
    except ReviewError as exc:
        st.warning(exc.message_zh)
        return
    c.mark_put(claim_id, MARK_KIND[status])
    st.rerun()


def _render_content(repo, llm, project_id: str, content) -> None:
    flash = st.session_state.pop("cf_edit_flash", None)
    if flash:
        tone, message = flash
        (st.success if tone == "ok" else st.warning)(message)

    counts = {"待核实": 0, "已人工确认": 0, "已驳回": 0}
    claims = repo.claims_for_content(content.id)
    for claim in claims:
        counts[STATUS_LABEL[claim.review_status]] += 1

    # ── 正文 ────────────────────────────────────────────────────────
    with c.plate(
        "02",
        "正文",
        f"v{content.version} · {TYPE_LABEL.get(content.content_type, content.content_type)}",
    ):
        st.markdown(f'<div class="cf-doc-title">{c.esc(content.title)}</div>', unsafe_allow_html=True)
        c.hint(f"v{content.version} · 生成于 {local_time(content.created_at):%Y-%m-%d %H:%M} · 改完保存会生成新版本，旧版仍可回看")

        issues = repo.list_issues(content.id)
        if issues:
            c.note(
                "；".join(
                    f"{issue.claim_id or '全文'}：{issue.detail or '—'}" for issue in issues
                ),
                bold="校验发现的问题（正文没有被自动改写，请你决定怎么改）：",
            )

        with st.form(f"edit_{content.id}"):
            body = st.text_area("正文（改完点保存，会产生新版本）", value=content.body, height=320)
            note = st.text_input("这次改了什么", placeholder="例如：删掉没有来源的那句")
            saved = st.form_submit_button("保存为新版本")
        if saved:
            try:
                result = edit_content(content.id, repo=repo, body=body, note=note, llm=llm)
            except (ReviewError, HumanConfirmationRequired) as exc:
                st.error(exc.message_zh)
            else:
                message = f"已保存为 v{result.content.version}"
                tone = "ok"
                recheck = result.recheck
                if recheck is not None:
                    if recheck.error:
                        tone = "warn"
                        message += f"；但重新抽取主张失败：{recheck.error}"
                    elif recheck.added:
                        message += f"；新正文里抽到 {recheck.added} 条主张，已标为待核实"
                # st.rerun() 会立刻清屏，提示必须先存起来、下一轮再显示（U 系列已记录过）。
                st.session_state["cf_edit_flash"] = (tone, message)
                # F-14：下一轮把版本选择器切到刚存的这一版。不能在当前轮直接写
                # widget key（Streamlit 会抛 WidgetAlreadyInstantiated），所以先寄存，
                # 由 render() 在建控件之前落值。
                st.session_state[SESSION_PENDING_VERSION] = (
                    content.project_id,
                    content.content_type.value,
                    result.content.version,
                )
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
            st.markdown('<div class="cf-flabel">配套口播文案 VOICEOVER</div>', unsafe_allow_html=True)
            if copies:
                latest_copy = max(copies, key=lambda item: item.version)
                c.hint(
                    f"已生成口播文案 v{latest_copy.version}（切到「视频文案（口播稿）」逐条审核）"
                )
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

    # ── 主张审核 ────────────────────────────────────────────────────
    with c.plate(
        "03",
        "主张审核",
        f"{len(claims)} 条 · 待核实 {counts['待核实']}",
    ):
        band = [
            ("待核实", f"!{counts['待核实']}" if counts["待核实"] else "0"),
            ("已人工确认", str(counts["已人工确认"])),
            ("已驳回", str(counts["已驳回"])),
            ("合计", str(len(claims))),
        ]
        cells = "".join(
            f'<div><div class="v{" alert" if v.startswith("!") else ""}">'
            f'{c.esc(v[1:] if v.startswith("!") else v)}</div>'
            f'<div class="k">{c.esc(k)}</div></div>'
            for k, v in band
        )
        st.markdown(f'<div class="cf-readout">{cells}</div>', unsafe_allow_html=True)

        if not claims:
            c.empty("这篇没有抽到事实性主张", "模型认为这段没有需要逐条核实的事实陈述——仍请你通读一遍。")
        elif counts["待核实"] == 0:
            st.success("本篇所有主张都已人工处理过。导出时待核实清单会写明这一情况。")
        else:
            c.hint("每条都要你亲手点一下：确认，或者驳回。模型不能替你把它们标成已确认。")

        for claim in claims:
            _claim_row(repo, claim)

    with st.expander("操作时间线（谁、什么时候、把什么改成了什么）"):
        events = [e for e in repo.list_events(content.project_id, limit=50)]
        if not events:
            st.caption("还没有操作记录。")
        for event in events:
            action = ACTION_ZH.get(str(event.action), str(event.action))
            target = TARGET_ZH.get(str(event.target_type), str(event.target_type))
            actor = ACTOR_ZH.get(str(event.actor_type), str(event.actor_type))
            change = ""
            if event.after_status:
                before = STATUS_ZH.get(str(event.before_status), str(event.before_status))
                after = STATUS_ZH.get(str(event.after_status), str(event.after_status))
                change = f" · {before}→{after}"
            st.markdown(
                f"- `{local_time(event.created_at):%m-%d %H:%M}` **{action}** · "
                f"{target} `{event.target_id[-8:]}` · {actor}"
                + change
                + (f" · 备注：{event.note}" if event.note else "")
            )


def render(settings: Settings) -> None:
    repo = get_repo(settings)
    llm = get_llm(settings)
    project_id, project = require_project(repo)

    # F-14：上一轮保存了新版本时，先把版本选择器的值改好，再建控件。
    pending_version = st.session_state.pop(SESSION_PENDING_VERSION, None)
    if pending_version:
        pending_project, pending_type, pending_number = pending_version
        st.session_state[
            f"cf_content_version_{pending_project}_{pending_type}"
        ] = pending_number

    contents = repo.list_contents(project_id) if project else []
    pending_total = sum(
        1
        for item in contents
        for claim in repo.claims_for_content(item.id)
        if claim.review_status is ReviewStatus.needs_review
    )
    newest = max((item.version for item in contents), default=0)

    c.page_header(
        "内容编辑与审核",
        "正文可改；每条事实性主张都要能指回一条资料。确认与驳回只能由人按下。",
        eyebrow=f"CREATORFLOW · ③ 内容编辑与审核 · V{VERSION}",
        readout=[
            ("待核实", f"!{pending_total}" if pending_total else "0"),
            ("内容版本", f"v{newest}" if newest else "—"),
            ("资料", f"{len(repo.list_sources(project_id)) if project else 0} 条"),
        ],
        page_key="editor",
    )
    mode_banner(settings)

    if not project:
        c.empty("还没有项目", "请先在「① 项目与资料」里新建项目，或载入一个演示示例。")
        c.next_step("回 ① 项目与资料 建项目、加资料", "有了资料和策略，这一页才能写出有出处的内容")
        footer(settings, VERSION)
        return

    sources_all = repo.list_sources(project_id)
    strategies = repo.list_strategies(project_id)
    content_type = st.radio(
        "内容类型",
        list(ContentType),
        format_func=lambda t: TYPE_LABEL[t],
        horizontal=True,
        key=f"cf_content_type_{project_id}",
    )

    # ── 01 生成设置（可选下游：默认收起） ───────────────────────────
    _cards = st.session_state.get(f"cf_fact_cards_{project_id}") or {}
    _card_n = len(_cards.get("cards") or ())
    c.hint(
        "这一页是下游：先把 ① 的「读懂这批资料」做出来，再写内容。"
        + (f" 现在有 {_card_n} 张事实卡可用。" if _card_n else " 现在还没有事实卡，写出来的每句话都会是「待核实」。")
    )
    _filtered_now = [item for item in contents if item.content_type == content_type]
    with c.plate(
        "01",
        "写内容（可选）",
        f"{len(sources_all)} 条资料 · {len(strategies)} 版策略",
    ):
        with st.expander(
            f"写一版{TYPE_LABEL[content_type]}（点开调整：参考哪些资料、哪版策略、我的要求）",
            expanded=not _filtered_now,
        ):
            cols = st.columns([3, 2], vertical_alignment="bottom")
            with cols[0]:
                picked_sources: list[str] = []
                if sources_all:
                    picked_sources = st.multiselect(
                        "这次参考哪些资料",
                        options=[item.source_id for item in sources_all],
                        default=[item.source_id for item in sources_all],
                        format_func=lambda sid: next(
                            (f"{sid} · {item.title[:24]}" for item in sources_all if item.source_id == sid),
                            sid,
                        ),
                        key=f"cf_gen_sources_{project_id}",
                        help="模型只会看到你勾选的资料，也只会引用它们。",
                    )
                else:
                    st.warning("这个项目还没有资料，生成出来的内容会全部标为待核实。")
            with cols[1]:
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
                    c.hint("还没有策略：先到「② 策略工作台」生成一版，这里会自动参考最新那版。")

            user_note = st.text_area(
                "我的想法 / 要求（可留空）",
                key=f"cf_gen_note_{project_id}",
                height=76,
                placeholder="例如：开头要提到价格；不要用「宝子们」这种称呼；结尾引导到店体验。",
            )

            filtered = [item for item in contents if item.content_type == content_type]
            action, meta = st.columns([1, 2], vertical_alignment="center")
            generate_clicked = action.button(
                "再生成一版" if filtered else "生成内容",
                type="primary",
                help="新版本会重新走一遍生成与校验",
            )
            meta.markdown(
                f'<div class="cf-hint">{c.esc(TYPE_LABEL[content_type])} · '
                f'{"已有 " + str(len(filtered)) + " 个版本" if filtered else "还没有生成过"} · '
                "每条事实性主张生成后默认是「待核实」</div>",
                unsafe_allow_html=True,
            )

    if generate_clicked:
        run, error = _generate(
            repo,
            llm,
            project_id,
            content_type,
            # 空列表 = 一条都没选，服务层会明确拒绝；不能写成 `or None`，
            # 否则"取消勾选"会被悄悄解释成"用全部资料"，与旁边的说明相反。
            source_ids=picked_sources,
            strategy_id=strategy_choice,
            user_note=user_note,
        )
        if run is not None:
            st.rerun()

    if not filtered:
        c.empty(
            f"还没有{TYPE_LABEL[content_type]}",
            "点上面的按钮生成一版，就能在这里改正文、改分镜、逐条过主张。"
            "生成的内容里每条事实性主张都会默认是「待核实」。",
        )
        c.next_step(f"点上面生成一版{TYPE_LABEL[content_type]}", "生成后这里会出现正文、分镜表和主张清单")
        footer(settings, VERSION)
        return

    versions = {item.version: item for item in filtered}
    chosen = st.selectbox(
        "版本",
        sorted(versions, reverse=True),
        index=0,
        format_func=lambda v: f"v{v} · {versions[v].title}",
        key=f"cf_content_version_{project_id}_{content_type.value}",
    )
    content = versions[chosen]

    _render_content(repo, llm, project_id, content)
    graph_view.render_graph_block(repo, project, llm)
    pending_left = sum(
        1
        for claim in repo.claims_for_content(content.id)
        if claim.review_status is ReviewStatus.needs_review
    )
    if pending_left:
        c.next_step(
            f"还有 {pending_left} 条待核实，逐条确认或驳回后再导出",
            "导出的文件会把它们原样列进「待核实清单」，不会替你标成已确认",
        )
    else:
        c.next_step("这条内容已经全部过审，可以去 ④ 导出", "导出会带上正文、待核实清单和审核记录")
    footer(settings, VERSION)
