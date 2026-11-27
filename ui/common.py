"""页面共用件：模式横幅、页头、页脚读数条。

只做渲染，不做业务判断——业务在 services，数据在 storage，这里只有排版。
真正的零件在 ui/components.py（有 HTML 的那部分），这里保留旧名字，
免得四页和 tests 里的导入失效。
"""

from __future__ import annotations

import streamlit as st

from config.providers import get_provider
from config.settings import Settings
from ui import components

MODE_LABEL = {
    "mock": "🧪 离线演示模式",
    "live": "🔗 真实模型模式",
    "replay": "📼 录制回放模式",
}

# 横幅里的中文标签去掉 emoji：1.66 的 st.info 会把正文开头的 emoji 抽成"放大图标"，
# 在纸面排版里那颗彩色图标比字还抢眼，所以横幅显式传 icon="" 并把标签改成纯文字。
_NO_EMOJI = {k: v.split(" ", 1)[1] for k, v in MODE_LABEL.items()}


def page_header(title: str, subtitle: str = "", icon: str = "", **kwargs) -> None:
    """兼容旧签名；新页面直接用 ui.components.page_header。"""
    eyebrow = kwargs.pop("eyebrow", "")
    if icon and not eyebrow:
        eyebrow = f"CREATORFLOW · {icon} {title}"
    components.page_header(title, subtitle, eyebrow=eyebrow, **kwargs)


def mode_banner(settings: Settings) -> None:
    """把当前模式说清楚，避免评审或自己误把样例当真实效果。

    必须是 st.info（测试按 app.info 断言「离线演示」），颜色由 theme 统一压平。
    """
    mode = settings.effective_mode
    reason = settings.mode_reason
    if mode == "mock":
        st.info(
            f"**{_NO_EMOJI['mock']}** — {reason}。\n\n"
            "生成的文字是固定样例，用于演示完整流程与校验机制；"
            "**不代表模型真实能力**，请勿把它当作真实生成效果。",
            icon="",
        )
    elif mode == "live":
        # 接第二家之后，"用的是哪一家"和"用的哪个模型"一样重要：
        # 同样的模型名在不同服务商上可能是两个不同的东西。
        profile = get_provider(settings.llm_provider)
        where = (
            f"（{profile.label}）"
            if profile is not None and profile.key not in ("auto", "custom")
            else ""
        )
        st.success(
            f"**{_NO_EMOJI['live']}** — 模型 `{settings.model}`{where}，"
            f"接口 `{settings.base_url}`，超时 {settings.timeout_s}s。",
            icon="",
        )
    else:
        st.warning(f"**{_NO_EMOJI['replay']}** — {reason}。", icon="")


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


def footer(settings: Settings, version: str, page: str = "") -> None:
    """页脚读数条：一行等宽事实，替代原来的 st.caption。"""
    components.footer_reading(settings, version, page=page)
