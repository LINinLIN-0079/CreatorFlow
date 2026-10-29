"""页面 ② 策略工作台。

展示并编辑传播策略：目标、受众洞察、核心信息、内容支柱、渠道计划、执行清单、缺失信息。
P0 为界面骨架；P2（11-03~11-12）接入生成与落库。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from ui.common import footer, mode_banner, not_ready, page_header

VERSION = "0.1.0"


def render(settings: Settings) -> None:
    page_header(
        "策略工作台",
        "模型基于你的资料给出传播策略；「受众洞察」里凡是推断都标明为假设，可改可删",
        icon="②",
    )
    mode_banner(settings)

    st.divider()
    not_ready(
        "P2（11-03 ~ 11-12，生成流水线与策略落库）",
        [
            "生成按钮：按当前项目 + 资料生成一版策略，记录模型名、提示词版本、耗时与成败",
            "七个板块：传播目标 / 受众洞察（含「假设」标记）/ 核心信息 / 内容支柱 / 渠道计划 / 执行清单 / 缺失信息",
            "每个板块可编辑，保存为新版本；旧版本只读保留",
            "重新生成不会覆盖历史版本，只在版本列表里新增一条",
        ],
    )

    st.divider()
    st.subheader("为什么策略要单独一页")
    st.markdown(
        "- **先想清楚再写**：先定目标与受众，再写文案，避免直接让模型「来十条抖音文案」。\n"
        "- **假设要显形**：受众洞察里「年轻人喜欢国潮」如果没有资料支撑，就必须标成假设，"
        "而不是混在结论里。\n"
        "- **可追溯**：每条核心信息最终都会落到内容里的具体主张上，主张再回到来源。"
    )

    footer(settings, VERSION)
