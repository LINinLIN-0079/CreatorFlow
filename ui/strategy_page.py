"""页面 ② 策略工作台。

输入是项目的资料，输出是「可执行」的传播策略：目标、受众洞察（明确标为假设）、
核心信息、内容支柱、渠道计划、执行清单、还缺什么信息。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from services.errors import ServiceError
from services.strategy_service import generate_strategy
from ui.common import footer, page_header, mode_banner
from ui.runtime import get_llm, get_repo, require_project

VERSION = "0.1.0"


def _render_strategy(strategy) -> None:
    st.markdown(f"#### 传播目标\n{strategy.objective or '—'}")

    st.markdown("#### 受众洞察")
    for item in strategy.audience_insights:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        is_assumption = item.get("is_assumption", True) if isinstance(item, dict) else True
        tag = "**〔假设，待验证〕** " if is_assumption else ""
        st.markdown(f"- {tag}{text}")

    st.markdown("#### 核心信息")
    for item in strategy.key_messages:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        priority = item.get("priority", "") if isinstance(item, dict) else ""
        st.markdown(f"- {text}" + (f"  `优先级 {priority}`" if priority else ""))

    cols = st.columns(2)
    with cols[0]:
        st.markdown("#### 内容支柱")
        for item in strategy.content_pillars:
            name = item.get("name", "") if isinstance(item, dict) else str(item)
            angle = item.get("angle", "") if isinstance(item, dict) else ""
            st.markdown(f"- **{name}**：{angle}")
    with cols[1]:
        st.markdown("#### 渠道计划")
        for item in strategy.channel_plan:
            if not isinstance(item, dict):
                st.markdown(f"- {item}")
                continue
            st.markdown(
                f"- **{item.get('platform', '')}** · {item.get('cadence', '')}"
                f"  \n{item.get('note', '')}"
            )

    st.markdown("#### 执行清单")
    for i, item in enumerate(strategy.execution_checklist, start=1):
        if isinstance(item, dict):
            st.markdown(
                f"{i}. {item.get('step', '')} — 责任：{item.get('owner', '')}；"
                f"时间：{item.get('due_hint', '')}"
            )
        else:
            st.markdown(f"{i}. {item}")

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

    latest = repo.latest_strategy(project_id)
    left, right = st.columns([1, 3])
    with left:
        clicked = st.button(
            "生成新版本策略" if latest else "生成传播策略",
            type="primary",
            disabled=not sources,
            help=None if sources else "至少需要一条资料才能生成",
        )
    with right:
        if latest:
            st.caption(f"当前最新：v{latest.version} · 生成于 {latest.created_at:%m-%d %H:%M}")
        else:
            st.caption("还没有策略。点左边生成第一版。")

    if clicked:
        with st.spinner("正在生成策略……（失败会自动重试，最多 5 次）"):
            try:
                run = generate_strategy(project_id, repo=repo, llm=llm)
            except ServiceError as exc:
                st.error(f"生成失败：{exc.message_zh}")
                if exc.error_class:
                    st.caption(f"错误类型：`{exc.error_class}`")
                st.stop()
        st.success(f"已生成策略 v{run.strategy.version}")
        st.caption(
            f"模式 `{run.llm.mode}` · 提示词 `{run.llm.prompt_version}` · "
            f"耗时 {run.llm.elapsed_ms} ms · 尝试 {len(run.llm.attempts)} 次"
        )
        latest = run.strategy

    st.divider()
    if latest is None:
        st.info("生成后会在这里看到目标、洞察、核心信息、内容支柱、渠道计划与执行清单。")
    else:
        _render_strategy(latest)
        with st.expander("版本历史"):
            for draft in repo.list_strategies(project_id):
                st.markdown(
                    f"- v{draft.version} · {draft.created_at:%Y-%m-%d %H:%M} · "
                    f"{(draft.objective or '')[:40]}"
                )

    footer(settings, VERSION)
