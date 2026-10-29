"""页面 ③ 内容编辑与审核（本项目的核心页）。

左侧正文可编辑，右侧逐条列出「事实性主张」及其来源与状态。
只有人能把一条主张标成「已人工确认」——模型做不到。
P0 为界面骨架；P3（11-13~11-17）接入校验与审核。
"""

from __future__ import annotations

import streamlit as st

from config.settings import Settings
from ui.common import footer, key_value_table, mode_banner, not_ready, page_header

VERSION = "0.1.0"


def render(settings: Settings) -> None:
    page_header(
        "内容编辑与审核",
        "两类内容：短视频脚本、社交文案。正文可改；每一条事实性主张都要能指回一条资料",
        icon="③",
    )
    mode_banner(settings)

    st.divider()
    not_ready(
        "P3（11-13 ~ 11-17，来源校验、状态裁决与人工确认）",
        [
            "内容切换：短视频脚本 / 社交文案，各自独立版本号",
            "正文编辑器 + 结构化分镜（镜头号、时长、画面、旁白、字幕）",
            "主张表：主张文本 / 关联来源 / 状态 / 备注，逐条可点「确认无误」或「驳回」",
            "来源无效时标红显示并说明原因，正文里的引用标记同步标红但**不改写你的原文**",
            "版本列表与操作时间线（谁在什么时候改了什么）",
        ],
    )

    st.divider()
    st.subheader("三种状态，含义必须分清")
    key_value_table(
        [
            ("待核实", "系统默认值。来源已关联但它仍是待核实——**关联来源 ≠ 事实已被确认**"),
            ("已人工确认", "只能由人点击产生，且会记下时间与备注；模型无权写入"),
            ("已驳回", "人判断这条不成立或不适合传播，导出时不会作为可用内容出现"),
        ],
        ("状态", "含义"),
    )
    st.caption(
        "模型给我们的 JSON 里根本没有「状态」这个字段——它想标也标不了。"
        "这是「不编造事实」这条红线的技术兜底。"
    )

    footer(settings, VERSION)
