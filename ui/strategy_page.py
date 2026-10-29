"""页面 ② 策略工作台。

输入是项目的资料，输出是「可执行」的传播策略：目标、受众洞察（明确标为假设）、
核心信息、内容支柱、渠道计划、执行清单、还缺什么信息。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from core.schemas import as_dict
from services.errors import ServiceError
from services.export_service import export_strategy
from services.strategy_service import generate_strategy
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"


def _render_strategy(strategy) -> None:
    st.markdown(f"#### 传播目标\n{strategy.objective or '—'}")

    st.markdown("#### 受众洞察")
    for item in strategy.audience_insights:
        data = as_dict(item)
        text = data.get("text", "")
        is_assumption = data.get("is_assumption", True)
        tag = "**〔假设，待验证〕** " if is_assumption else ""
        st.markdown(f"- {tag}{text}")

    st.markdown("#### 核心信息")
    for item in strategy.key_messages:
        data = as_dict(item)
        text = data.get("text", "")
        priority = data.get("priority", "")
        st.markdown(f"- {text}" + (f"  `优先级 {priority}`" if priority else ""))

    cols = st.columns(2)
    with cols[0]:
        st.markdown("#### 内容支柱")
        for item in strategy.content_pillars:
            data = as_dict(item)
            name = data.get("name", "")
            angle = data.get("angle", "")
            st.markdown(f"- **{name}**：{angle}")
    with cols[1]:
        st.markdown("#### 渠道计划")
        for item in strategy.channel_plan:
            data = as_dict(item)
            st.markdown(
                f"- **{data.get('platform', '')}** · {data.get('cadence', '')}"
                f"  \n{data.get('note', '')}"
            )

    st.markdown("#### 执行清单")
    for i, item in enumerate(strategy.execution_checklist, start=1):
        data = as_dict(item)
        st.markdown(
            f"{i}. {data.get('step', '')} — 责任：{data.get('owner', '')}；"
            f"时间：{data.get('due_hint', '')}"
        )

    if strategy.missing_information:
        st.warning("**还缺这些信息**（模型主动说明，不是它编的）：")
        for item in strategy.missing_information:
            st.markdown(f"- {item}")


def render(settings: Settings) -> None:
    page_header(
        "策略工作台",
        "从资料到可执行方案：目标 → 洞察（标为假设）→ 核心信息 → 支柱 → 渠道 → 清单",
        icon="②",
    )
    mode_banner(settings)
    repo = get_repo(settings)
    llm = get_llm(settings)

    project_id, project = require_project(repo)
    if not project:
        st.info("请先在「① 项目与资料」里新建项目或载入一个演示示例。")
        footer(settings, VERSION)
        return

    sources = repo.list_sources(project_id)
    st.caption(f"当前项目：**{project.name}** · 资料 {len(sources)} 条")

    # 选资料：默认全选（多数情况就是全用），但允许这次只用其中几条——
    # 比如新拿到的两三条资料要单独试一版，不想让旧资料把方向带偏。
    by_id = {item.source_id: item for item in sources}
    chosen: list[str] = []
    if sources:
        labels = {
            item.source_id: f"{item.source_id} · {item.title}"
            + ("（演示）" if item.is_demo_data else "")
            for item in sources
        }
        chosen = st.multiselect(
            "这次用哪些资料",
            options=[item.source_id for item in sources],
            default=[item.source_id for item in sources],
            format_func=lambda sid: labels.get(sid, sid),
            key=f"cf_strategy_sources_{project_id}",
            help="只喂给模型的资料会被当成「本次的事实边界」；没选的资料它看不到，也就不会引用。",
        )
        if not chosen:
            st.warning("至少要选一条资料。")
        elif len(chosen) < len(sources):
            st.caption(
                f"本次只用 {len(chosen)}/{len(sources)} 条资料："
                + "、".join(chosen)
                + "。没选的资料模型看不到。"
            )

    flash = st.session_state.pop("cf_strategy_flash", None)
    if flash:
        st.success(flash["text"])
        st.caption(flash["detail"])

    versions = repo.list_strategies(project_id)  # version DESC
    latest = versions[0] if versions else None

    left, right = st.columns([1, 2])
    with left:
        clicked = st.button(
            "生成新版本策略" if latest else "生成传播策略",
            type="primary",
            disabled=not chosen,
            help=None if chosen else "至少需要一条资料才能生成",
        )
    with right:
        if latest:
            st.caption(f"最新：v{latest.version} · 生成于 {latest.created_at:%m-%d %H:%M} · 共 {len(versions)} 版")
        else:
            st.caption("还没有策略。点左边生成第一版。")

    if clicked:
        with st.spinner("正在生成策略……（失败会自动重试，最多 5 次）"):
            try:
                run = generate_strategy(
                    project_id, repo=repo, llm=llm, source_ids=chosen
                )
            except ServiceError as exc:
                st.error(f"生成失败：{exc.message_zh}")
                if exc.error_class:
                    st.caption(f"错误类型：`{exc.error_class}`")
                st.stop()
        st.session_state["cf_strategy_flash"] = {
            "text": f"已生成策略 v{run.strategy.version}",
            "detail": (
                f"模式 `{run.llm.mode}` · 提示词 `{run.llm.prompt_version}` · "
                f"耗时 {run.llm.elapsed_ms} ms · 尝试 {len(run.llm.attempts)} 次 · "
                f"用资料 {len(chosen)}/{len(sources)} 条"
            ),
        }
        st.rerun()

    st.divider()
    if not versions:
        st.info("生成后会在这里看到目标、洞察、核心信息、内容支柱、渠道计划与执行清单。")
        footer(settings, VERSION)
        return

    # 版本切换：只读旧版本，不覆盖、不删除。key 里带上版本数量，
    # 新生成一版后自动回到最新版，而不是停在旧的选择上。
    labels = [
        f"v{d.version} · {d.created_at:%m-%d %H:%M}"
        + ("（最新）" if d.version == latest.version else "")
        for d in versions
    ]
    picked = st.selectbox(
        "查看哪一版策略",
        labels,
        index=0,
        key=f"cf_strategy_version_{project_id}_{len(versions)}",
        help="历史版本只读；要改内容请用「生成新版本策略」再对比。",
    )
    shown = versions[labels.index(picked)]

    if shown.version != latest.version:
        st.caption(
            f"正在查看历史版本 v{shown.version}（最新为 v{latest.version}）。"
            "另外两个页面的「生成内容」默认引用最新一版策略。"
        )
    _render_strategy(shown)

    # 策略也要能单独带走：教练/队友看的是这一版策略，不该逼他们导整份方案。
    export_col, note_col = st.columns([1, 3])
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
    note_col.caption("导出会记进「④ 导出与历史」的历史表里，同时写一条导出事件。")

    with st.expander("版本历史（含目标首句，用于比对）"):
        for draft in versions:
            mark = " ← 正在查看" if draft.version == shown.version else ""
            st.markdown(
                f"- v{draft.version} · {draft.created_at:%Y-%m-%d %H:%M} · "
                f"{(draft.objective or '')[:40]}{mark}"
            )

    footer(settings, VERSION)
