"""页面共用组件：模式横幅、页头、未就绪占位。

只做渲染，不做业务判断——业务在 services，数据在 storage，这里只有排版。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings

MODE_LABEL = {
    "mock": "🧪 离线演示模式",
    "live": "🔗 真实模型模式",
    "replay": "📼 录制回放模式",
}


def page_header(title: str, subtitle: str = "", icon: str = "") -> None:
    st.title(f"{icon} {title}".strip())
    if subtitle:
        st.caption(subtitle)


def mode_banner(settings: Settings) -> None:
    """把当前模式说清楚，避免评审或自己误把样例当真实效果。"""
    mode = settings.effective_mode
    reason = settings.mode_reason
    if mode == "mock":
        st.info(
            f"**{MODE_LABEL['mock']}** — {reason}。\n\n"
            "生成的文字是固定样例，用于演示完整流程与校验机制；"
            "**不代表模型真实能力**，请勿把它当作真实生成效果。"
        )
    elif mode == "live":
        st.success(
            f"**{MODE_LABEL['live']}** — 模型 `{settings.model}`，"
            f"接口 `{settings.base_url}`，超时 {settings.timeout_s}s。"
        )
    else:
        st.warning(f"**{MODE_LABEL['replay']}** — {reason}。")


def not_ready(stage: str, points: list[str]) -> None:
    """占位卡片：明确告诉用户这一页什么时候好、会有什么。"""
    st.warning(f"本页将在 **{stage}** 接入真实数据，当前是界面骨架。")
    if points:
        st.markdown("到这里会看到：")
        for point in points:
            st.markdown(f"- {point}")


def key_value_table(rows: list[tuple[str, str]], headers: tuple[str, str]) -> None:
    lines = [f"| {headers[0]} | {headers[1]} |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in rows]
    st.markdown("\n".join(lines))


def footer(settings: Settings, version: str) -> None:
    st.divider()
    st.caption(
        f"CreatorFlow v{version} · Python {settings.python_version} · "
        f"模式 `{settings.effective_mode}` · 数据文件 `{settings.db_path}`"
    )
