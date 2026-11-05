"""② 策略工作台 —— 方向 D「案卷」重写。
本次改动：① 页头换成眉标 + 标题 + 读数带（当前版本 / 假设待验证 / 用到的资料）；
          ② 生成失败不再 with st.spinner + st.stop（会永远停在"正在生成"），改 st.status 收口；
          ③ 正文按 目标 → 洞察 → 核心信息 → 支柱 → 渠道 → 清单 排成字段表 + 双列面板。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from core.ids import local_time
from core.schemas import as_dict
from services.errors import ServiceError
from services.export_service import export_strategy
from services.strategy_service import generate_strategy
from ui import components as c
from ui.common import footer, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"


def _flag(value) -> str:
    return str(getattr(value, "value", value))


def _assumptions(draft) -> int:
    """这一版里有几处被模型自己标成「假设」。"""
    return sum(1 for item in draft.audience_insights if as_dict(item).get("is_assumption", True))


def _receipt(repo, draft) -> None:
    """生成凭据：用哪版提示词、哪个模型、多久、试了几次——都在库里，不是猜的。"""
    run = repo.get_prompt_run(draft.prompt_run_id) if draft.prompt_run_id else None
    if run is None:
        c.receipt([("模型", "—"), ("提示词", "—"), ("耗时", "—"), ("尝试", "—"), ("模式", "—")])
        return
    c.receipt(
        [
            ("模型", run.model_name or "—"),
            ("提示词", run.prompt_version),
            ("耗时", f"{run.latency_ms} ms"),
            ("尝试", f"{run.attempt} 次"),
            ("模式", _flag(run.llm_mode)),
        ]
    )


def _render_body(draft) -> None:
    """策略正文：能扫读、能念出来、不美化。"""
    c.fields([("目标 OBJECTIVE", draft.objective or "—")])

    insights = [as_dict(item) for item in draft.audience_insights]
    if insights:
        c.fields(
            [
                (
                    f"受众洞察 {i}",
                    item.get("text", ""),
                    bool(item.get("is_assumption", True)),
                )
                for i, item in enumerate(insights, start=1)
            ]
        )
    else:
        c.hint("模型没有给出受众洞察——这条策略在「对谁说话」上是空的。")

    messages = [as_dict(item) for item in draft.key_messages]
    if messages:
        c.fields(
            [
                (f"核心信息 {i} · 优先级 {item.get('priority', '—')}", item.get("text", ""))
                for i, item in enumerate(messages, start=1)
            ]
        )

    left, right = st.columns(2)
    with left:
        st.markdown('<div class="cf-flabel">内容支柱 PILLARS</div>', unsafe_allow_html=True)
        for item in draft.content_pillars:
            data = as_dict(item)
            st.markdown(f"**{c.esc(data.get('name', ''))}**　{data.get('angle', '')}")
    with right:
        st.markdown('<div class="cf-flabel">渠道计划 CHANNELS</div>', unsafe_allow_html=True)
        for item in draft.channel_plan:
            data = as_dict(item)
            # cadence 来自模型/检索网页，必须转义后再进 raw HTML
            st.markdown(
                f"**{c.esc(data.get('platform', ''))}**　{c.esc(data.get('cadence', ''))}",
                unsafe_allow_html=True,
            )
            if data.get("note"):
                st.caption(data["note"])

    if draft.execution_checklist:
        st.markdown('<div class="cf-flabel">执行清单 CHECKLIST</div>', unsafe_allow_html=True)
        for i, item in enumerate(draft.execution_checklist, start=1):
            data = as_dict(item)
            st.markdown(
                f'<div class="cf-step"><span class="no">{i:02d}</span>'
                f'<span class="t">{c.esc(data.get("step", ""))}</span>'
                f'<span class="m">{c.esc(data.get("owner", "") or "未指定")} · '
                f'{c.esc(data.get("due_hint", "") or "未指定")}</span></div>',
                unsafe_allow_html=True,
            )

    if draft.missing_information:
        c.note(
            "；".join(draft.missing_information),
            bold="还缺这些信息（模型主动说明，不是它编的）：",
        )


def render(settings: Settings) -> None:
    repo = get_repo(settings)
    project_id, project = require_project(repo)

    sources = repo.list_sources(project_id) if project else []
    versions = repo.list_strategies(project_id) if project else []  # version DESC
    latest = versions[0] if versions else None
    pending_assumptions = _assumptions(latest) if latest else 0

    c.page_header(
        "策略工作台",
        "把资料变成一份能照着执行的策略。每一版都留底，能回看、能比对。",
        eyebrow=f"CREATORFLOW · ② 策略工作台 · V{VERSION}",
        readout=[
            ("当前版本", f"v{latest.version}" if latest else "—"),
            ("假设待验证", f"!{pending_assumptions}" if pending_assumptions else "0"),
            ("资料", f"{len(sources)} 条"),
        ],
        page_key="strategy",
    )
    mode_banner(settings)

    if not project:
        c.empty("还没有项目", "请先在「① 项目与资料」里新建项目，或载入一个演示示例。")
        c.next_step("回 ① 项目与资料 建项目、加资料", "策略是按资料写的，没有资料只能写空话")
        footer(settings, VERSION)
        return

    if latest and pending_assumptions:
        c.note(
            f"这条策略里有 {pending_assumptions} 处假设——生成时没有资料能支撑，执行前需要你自己确认。"
            "标了「假设」的地方，别当成已经查证过的事实。",
            bold="待验证",
        )

    # ── 01 资料与版本 ────────────────────────────────────────────────
    by_id = {item.source_id: item for item in sources}

    def _tag_label(sid: str) -> str:
        """多选标签只留「编号 · 具体的名字」：去掉「演示资料 · 」这类前缀和括号注释，
        整行放下 8 条也不会顶出框。"""
        item = by_id.get(sid)
        if item is None:
            return sid
        core = item.title.split(" · ")[-1]
        core = core.replace("（", "(").split("(")[0].strip() or core
        if len(core) > 8:
            core = core[:8] + "…"
        return f"{sid} · {core}"

    version_labels = [
        f"v{draft.version} · {local_time(draft.created_at):%m-%d %H:%M}"
        + ("（最新）" if latest and draft.version == latest.version else "")
        for draft in versions
    ]

    with c.plate(
        "01",
        "资料与版本",
        f"{len(sources)} 条资料 · {len(versions)} 个版本" if versions else f"{len(sources)} 条资料",
    ):
        # 整行：3:2 列里只剩 622px，8 条标签会顶出框、压住下面的按钮。
        chosen = st.multiselect(
            "这次用哪些资料",
            options=[item.source_id for item in sources],
            default=[item.source_id for item in sources],
            format_func=_tag_label,
            key=f"cf_strategy_sources_{project_id}",
            help="只喂给模型的资料会被当成「本次的事实边界」；没选的资料它看不到，也就不会引用。",
            disabled=not sources,
        )

        if sources and not chosen:
            st.warning("至少要选一条资料。")
        elif sources and len(chosen) < len(sources):
            c.hint(
                f"本次只用 {len(chosen)}/{len(sources)} 条资料："
                + "、".join(chosen)
                + "。没选的资料模型看不到。"
            )

        ver_col, action_col, meta_col = st.columns([2, 2, 2], vertical_alignment="center")
        with ver_col:
            if versions:
                picked = st.selectbox(
                    "查看哪一版策略",
                    version_labels,
                    index=0,
                    key=f"cf_strategy_version_{project_id}_{len(versions)}",
                    help="历史版本只读；要改内容请用「生成新版本策略」再对比。",
                )
                shown = versions[version_labels.index(picked)]
            else:
                shown = None

        with action_col:
            clicked = st.button(
                "生成新版本策略" if latest else "生成传播策略",
                type="primary",
                disabled=not chosen,
                help=None if chosen else "至少需要一条资料才能生成",
            )
        with meta_col:
            if latest:
                st.markdown(
                    f'<div class="cf-hint">最新 v{latest.version} · 生成于 '
                    f'{local_time(latest.created_at):%m-%d %H:%M} · 失败会自动重试，最多 5 次，不会覆盖旧版本</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    '<div class="cf-hint">还没有策略。点左边生成第一版，会写进库、留版本号。</div>',
                    unsafe_allow_html=True,
                )

    flash = st.session_state.pop("cf_strategy_flash", None)
    if flash:
        # 生成成功：墨线从左扫到底（M3），只演一次，不像进度条那样循环
        c.note(flash["text"], tone="ok", wipe=True, bold="已完成")
        c.hint(flash["detail"])

    if clicked:
        # 不能用 with st.spinner(...): st.stop()——页面会永远停在"正在生成"。
        # st.status 自己收尾：成功变 complete、失败变 error，错误信息留在页面上。
        run = None
        failure = None
        with st.status("正在生成策略……（失败会自动重试，最多 5 次）", expanded=False) as status:
            try:
                run = generate_strategy(project_id, repo=repo, llm=get_llm(settings), source_ids=chosen)
            except ServiceError as exc:
                failure = exc
                status.update(label=f"生成失败：{exc.message_zh}", state="error")
            else:
                status.update(label=f"已生成策略 v{run.strategy.version}", state="complete")

        if failure is not None:
            st.session_state["cf_mood"] = "sad"
            st.error(f"生成失败：{failure.message_zh}")
            if failure.error_class:
                st.caption(f"错误类型：`{failure.error_class}`")
        else:
            st.session_state["cf_mood"] = "happy"
            st.session_state["cf_strategy_flash"] = {
                "text": f"已生成策略 v{run.strategy.version}",
                "detail": (
                    f"模式 {run.llm.mode} · 提示词 {run.llm.prompt_version} · "
                    f"耗时 {run.llm.elapsed_ms} ms · 尝试 {len(run.llm.attempts)} 次 · "
                    f"用资料 {len(chosen)}/{len(sources)} 条"
                ),
            }
            st.rerun()

    if not latest:
        c.empty(
            "这一版还没有内容",
            "选好资料、点上面的「生成传播策略」，这里会出现目标、洞察、核心信息、内容支柱、渠道计划与执行清单。",
        )
        if sources:
            c.next_step("点「生成传播策略」写第一版", "生成前可以勾选这次用哪些资料")
        else:
            c.next_step("回 ① 项目与资料 加一条资料", "没有资料时生成出来的每句话都会标成「假设」")
        footer(settings, VERSION)
        return

    # ── 历史版本：说清你在看哪一版 ──────────────────────────────────
    if shown is not None and shown.version != latest.version:
        c.note(
            f"正在查看历史版本 v{shown.version}（最新为 v{latest.version}）。"
            "另外两个页面的「生成内容」默认引用最新一版策略。",
            wipe=True,
            wipe_on=True,
            bold="旧版本",
        )

    # ── 02 策略正文 ──────────────────────────────────────────────────
    with c.plate("02", "策略正文", f"v{shown.version} · 只读"):
        _receipt(repo, shown)
        _render_body(shown)

    # ── 03 版本留底 ──────────────────────────────────────────────────
    with c.plate("03", "版本留底", f"{len(versions)} 个版本 · 只增不减"):
        index = next(i for i, draft in enumerate(versions) if draft.id == shown.id)
        rows = []
        for i, draft in enumerate(versions):
            if draft.version == latest.version:
                state = "当前 · 最新"
            elif i == index:
                state = "← 正在查看"
            else:
                state = "历史"
            rows.append(
                [
                    f"v{draft.version}",
                    f"{local_time(draft.created_at):%m-%d %H:%M}",
                    (draft.objective or "—")[:28],
                    f"{_assumptions(draft)} 处",
                    state,
                ]
            )
        c.table(["版本", "生成时间", "目标（首句）", "假设", "状态"], rows, current=index)

        export_col, note_col = st.columns([1, 2], vertical_alignment="center")
        if export_col.button(
            "导出这一版策略（Markdown）",
            key=f"cf_export_strategy_{shown.id}",
            help="只导策略本体；正文与待核实清单在「④ 导出与历史」里导完整方案。",
        ):
            try:
                result = export_strategy(
                    project_id, repo=repo, export_dir=settings.export_dir, strategy_id=shown.id
                )
            except ServiceError as exc:
                st.error(exc.message_zh)
            else:
                st.success(f"已导出：{result.filename}")
                st.download_button(
                    "下载这份策略 Markdown",
                    data=result.doc.markdown,
                    file_name=result.filename,
                    mime="text/markdown",
                    key=f"cf_dl_strategy_{result.record.id}",
                )
        note_col.markdown(
            '<div class="cf-hint">导出会记进「④ 导出与历史」的历史表，并写一条导出事件。</div>',
            unsafe_allow_html=True,
        )

        with st.expander("版本历史（含目标首句，用于比对）"):
            for draft in versions:
                mark = " ← 正在查看" if draft.version == shown.version else ""
                st.markdown(
                    f"- v{draft.version} · {local_time(draft.created_at):%Y-%m-%d %H:%M} · "
                    f"{(draft.objective or '')[:40]}{mark}"
                )

    if versions:
        c.next_step(
            "去 ③ 内容编辑与审核，把这一版写成能发的东西",
            "短视频脚本、口播稿、社交文案都在那一页生成",
        )
    else:
        c.next_step("先在上面生成第一版策略", "生成前可以勾选这次用哪些资料")
    footer(settings, VERSION)
