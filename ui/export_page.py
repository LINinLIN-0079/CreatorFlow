"""页面 ④ 导出与历史（双 tab）。

导出：Markdown（含强制附带的「待核实清单」）。
历史：review_event 时间线 + 版本回看。
P0 为界面骨架；P4（11-18~11-20）接入导出与历史。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from ui.common import footer, mode_banner, not_ready, page_header

VERSION = "0.1.0"


def render(settings: Settings) -> None:
    page_header(
        "导出与历史",
        "交付物要能直接给不看代码的人用：一份 Markdown，正文 + 来源 + 待核实清单",
        icon="④",
    )
    mode_banner(settings)

    tab_export, tab_history = st.tabs(["📤 导出", "🕒 历史"])

    with tab_export:
        not_ready(
            "P4（11-18 ~ 11-20，导出服务与页面）",
            [
                "导出内容：项目摘要、策略、短视频脚本、社交文案、主张与来源对照表、待核实清单",
                "文件名规则：`项目编号_日期-时间_s策略版本-v内容版本-p待核实数.md`",
                "导出前提示「本次导出含 N 条待核实」，清单会被强制写进文件，不能关掉",
                "导出记录入库：谁、何时、导出了哪个版本、当时有多少条待核实",
            ],
        )
        st.warning(
            "**红线**：不允许「只导出好看的正文」。待核实项永远随文件一起走，"
            "这样评审能看见哪些部分还需要人工确认。"
        )

    with tab_history:
        not_ready(
            "P3 ~ P4",
            [
                "操作时间线：生成 / 编辑 / 标记确认 / 导出，各自由谁触发（AI / 人 / 系统）",
                "版本列表：策略与两类内容各自独立编号，旧版本只读",
                "回滚 = 以旧版本内容新建一个版本，历史不被改写",
            ],
        )

    footer(settings, VERSION)
