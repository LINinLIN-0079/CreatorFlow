"""页面级组件：把「一卷档案」的零件做成函数，四页只准用这里的东西。

规矩：
· 只输出 HTML 片段或调 Streamlit 原生控件，不碰业务、不读库；
· 所有用户内容一律 html.escape，避免项目名/资料标题里的字符把版面撕开；
· 颜色与字号不在这里写，全部走 ui/theme.py 的 class；
· 需要「只播一次」的动效，用这里的 marker 函数记 session_state。
"""

from __future__ import annotations

import html
from contextlib import contextmanager
from typing import Iterable, Iterator, Sequence

import streamlit as st

from config.settings import Settings
from ui.theme import enter_marker


def esc(value: object) -> str:
    """任何要进 HTML 的文本都过这里。"""
    return html.escape("" if value is None else str(value), quote=True)


# Markdown 也不是"安全格式"：`![](http://…)` 会被浏览器直接请求出去。
# 所以进 st.markdown 的行内文本要先过 md_inline()，把语法字符变成字面量。
_MD_ESCAPE = str.maketrans({ch: "\\" + ch for ch in "\\`*_[]#|<>"})


def md_inline(value: object) -> str:
    """把文本安全地塞进 Markdown 行内（标题、引用、列表项）。"""
    text = "" if value is None else str(value)
    return text.replace("\r", " ").replace("\n", " ").translate(_MD_ESCAPE)


# ── 逐行出场：给每行一个序号，CSS 用它算 animation-delay ───────────────
# 只有换页时才会播（见 ui/theme.py 的 enter_marker），页内点按钮不会重播。
# 序号放 session_state 而不是模块全局：AppTest 会并行跑多个会话。
_LINE = "cf_line_no"


def reset_lines() -> None:
    """每个页面开始渲染时清零。由 theme.apply_theme() 调用。"""
    st.session_state[_LINE] = 0


def _line_attr() -> str:
    """取下一个行号，返回 style 片段。

    序号封顶在 18：再多也只是把整页拖慢，不会更"逐行"。
    """
    index = int(st.session_state.get(_LINE, 0))
    st.session_state[_LINE] = index + 1
    return f' style="--i:{min(index, 18)}"'


# ── 页头 ─────────────────────────────────────────────────────────────
def page_header(
    title: str,
    subtitle: str = "",
    *,
    eyebrow: str = "",
    readout: Sequence[tuple[str, str]] | None = None,
    page_key: str = "",
) -> None:
    """页头：眉标 + 标题 + 一句说明 + 右上读数带。

    `st.title` 必须留在页面第一次标题位置（测试按 app.title[0] 断言页面名），
    所以眉标用 markdown 出，标题仍然走 st.title。
    """
    mark = enter_marker(page_key) if page_key else ""
    if mark:
        st.markdown(f'<span class="{mark}"></span>', unsafe_allow_html=True)

    if readout:
        left, right = st.columns([5, 3], vertical_alignment="top")
    else:
        left, right = st.container(), None

    with left:
        if eyebrow:
            st.markdown(
                f'<div class="cf-eyebrow cf-line"{_line_attr()}><i></i>{esc(eyebrow)}</div>',
                unsafe_allow_html=True,
            )
        st.title(title)
        if subtitle:
            st.markdown(
                f'<div class="cf-sub cf-line"{_line_attr()}>{esc(subtitle)}</div>',
                unsafe_allow_html=True,
            )

    if readout and right is not None:
        with right:
            readout_strip(readout)


def readout_strip(items: Sequence[tuple[str, str]], key: str = "") -> None:
    """读数带：值在上、标签在下。数字变化时滚一下（只在值真的变了时）。"""
    cache_key = "cf_readout_cache"
    cache = st.session_state.get(cache_key)
    if cache is None:
        cache = {}
        st.session_state[cache_key] = cache

    cells = []
    for label, value in items:
        slot = f"{key}:{label}"
        changed = key and cache.get(slot) not in (None, value)
        cache[slot] = value
        alert = value.strip().startswith("!")  # 约定：值以 ! 开头表示"要人注意"
        shown = value[1:] if alert else value
        cls = "v roll" if changed else "v"
        cells.append(
            f'<div class="cf-line"{_line_attr()}>'
            f'<div class="{cls}{" alert" if alert else ""}">{esc(shown)}</div>'
            f'<div class="k">{esc(label)}</div></div>'
        )
    st.markdown(f'<div class="cf-readout">{"".join(cells)}</div>', unsafe_allow_html=True)


# ── 分段与面板 ───────────────────────────────────────────────────────
def section(no: str, title: str, hint: str = "") -> None:
    """段标：`01 这次生成用了什么 ————— 生成凭据`。"""
    st.markdown(
        f'<div class="cf-sec cf-line"{_line_attr()}><span class="no">{esc(no)}</span>'
        f'<span class="t">{esc(title)}</span>'
        f'<span class="h">{esc(hint)}</span></div>',
        unsafe_allow_html=True,
    )


@contextmanager
def plate(no: str = "", title: str = "", hint: str = "") -> Iterator[None]:
    """带角标与发丝线的面板。内部可以放控件、表单、表格。"""
    with st.container(border=True):
        st.markdown('<span class="cf-plate" style="display:none"></span>', unsafe_allow_html=True)
        if title:
            st.markdown(
                f'<div class="cf-plate-head cf-line"{_line_attr()}><span class="no">{esc(no)}</span>'
                f'<span class="t">{esc(title)}</span>'
                f'<span class="h">{esc(hint)}</span></div>',
                unsafe_allow_html=True,
            )
        yield


def receipt(items: Sequence[tuple[str, str]]) -> None:
    """生成凭据：这次用了什么模型、哪版提示词、多久、几次、几条资料。"""
    cells = "".join(
        f'<div class="cf-line"{_line_attr()}><div class="k">{esc(k)}</div>'
        f'<div class="v">{esc(v)}</div></div>'
        for k, v in items
    )
    st.markdown(f'<div class="cf-receipt">{"".join(cells)}</div>', unsafe_allow_html=True)


def fields(pairs: Iterable[tuple]) -> None:
    """两列字段表。三元组第三位为 True 时标「假设」。"""
    cells = []
    for pair in pairs:
        label, value = pair[0], pair[1]
        assume = len(pair) > 2 and pair[2]
        cells.append(
            f'<div class="cf-field cf-line"{_line_attr()}><div class="k">{esc(label)}</div>'
            f'<div class="v{" assume" if assume else ""}">{esc(value)}</div></div>'
        )
    st.markdown(f'<div class="cf-fields">{"".join(cells)}</div>', unsafe_allow_html=True)


def note(
    text: str,
    *,
    wipe: bool = False,
    wipe_on: bool = False,
    bold: str = "",
    tone: str = "",
) -> None:
    """发丝线提示条：tone="ok" 收口成功（墨线扫过），tone="bad" 失败（抖一下）。

    默认是氧化红「待确认 / 还缺什么」。不做彩色侧边条，整框发丝线。
    """
    head = f"<b>{esc(bold)}</b> " if bold else ""
    classes = ["cf-note"]
    if tone in {"ok", "bad"}:
        classes.append(tone)
    if wipe:
        classes.append("wipe")
        if wipe_on:
            classes.append("on")
    st.markdown(
        f'<div class="{" ".join(classes)} cf-line"{_line_attr()}><span class="dia">◆</span>'
        f"<span>{head}{esc(text)}</span></div>",
        unsafe_allow_html=True,
    )


def hint(text: str) -> None:
    st.markdown(f'<div class="cf-hint cf-line"{_line_attr()}>{esc(text)}</div>', unsafe_allow_html=True)


def empty(title: str, desc: str) -> None:
    st.markdown(
        f'<div class="cf-empty cf-line"{_line_attr()}><div class="t">{esc(title)}</div>'
        f'<div class="d">{esc(desc)}</div></div>',
        unsafe_allow_html=True,
    )


def chip(text: str, kind: str = "") -> str:
    return f'<span class="cf-chip {kind}">{esc(text)}</span>'


_TABLE_COLS = {
    # (首列表头, 列数) -> 列宽。对不上就等分，宁可难看也别把字挤成竖排。
    ("编号", 5): "72px minmax(0,1fr) 88px 104px 68px",
    ("版本", 5): "62px 118px minmax(0,1fr) 60px 104px",
    ("内容", 5): "148px minmax(0,1fr) 74px 74px 118px",
    ("内容", 7): "176px minmax(0,1fr) 58px 58px 58px 58px 88px",
}


def table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    current: int | None = None,
    raw: bool = False,
) -> None:
    """只读小表：最后一列当状态（右对齐 mono），第一列当编号。

    用 grid 行而不是 `<table>`：Chromium 对 `<tr>` 上的 opacity 动画处理不稳，
    行边框会先画出来，逐行出场时看起来像一副骨架。
    """
    cols = _TABLE_COLS.get((str(headers[0]), len(headers)))
    if not cols:
        cols = " ".join(["minmax(0,1fr)"] * len(headers))
    head = "".join(f"<span>{esc(h)}</span>" for h in headers)
    out = [f'<div class="tr th cf-line"{_line_attr()}>{head}</div>']

    risk_words = ("待审核", "驳回", "失败", "未")
    for index, row in enumerate(rows):
        cells = []
        for pos, cell in enumerate(row):
            text = str(cell) if raw else esc(cell)
            if pos == 0:
                cells.append(f'<span class="num">{text}</span>')
            elif pos == len(row) - 1:
                # 状态列：需要人处理的那些字用氧化红顶出来，其余保持墨灰
                risky = any(word in str(cell) for word in risk_words)
                cells.append(f'<span class="st{" risk" if risky else ""}">{text}</span>')
            else:
                cells.append(f"<span>{text}</span>")
        cur = " cur" if current is not None and index == current else ""
        out.append(f'<div class="tr cf-line{cur}"{_line_attr()}>{"".join(cells)}</div>')

    st.markdown(
        f'<div class="cf-table" style="--cols:{cols}">{"".join(out)}</div>',
        unsafe_allow_html=True,
    )


# ── 新手引导：三步条 / 一句下一步 / 侧栏进度 ─────────────────────────
# 全部是纯 HTML：不新增控件，就不会打乱「导出按钮必须是页面第一个 button」
# 这类按元素顺序断言的测试。
_GUIDE_STEPS: tuple[tuple[str, str, str], ...] = (
    ("01", "导入消息", "粘贴 / 上传 / 示例"),
    ("02", "AI 提取", "抽实体与关系"),
    ("03", "人工审核", "逐条采纳或驳回"),
)


def guide_steps(current: int = 1, done: int = 0) -> None:
    """首屏三步条。只在「还没有消息」时出现，有消息就消失，不需要关闭按钮。"""
    cells = []
    for index, (no, title, sub) in enumerate(_GUIDE_STEPS, start=1):
        state = "done" if index <= done else ("on" if index == current else "")
        cells.append(
            f'<div class="st {state}"><span class="no">{esc(no)}</span>'
            f'<span class="t">{esc(title)}</span>'
            f'<span class="d">{esc(sub)}</span></div>'
        )
    st.markdown(
        f'<div class="cf-guide cf-line"{_line_attr()}>'
        f'<div class="hd"><i></i>从这里开始 · 三步能出第一张图谱</div>'
        f'<div class="row">{"".join(cells)}</div>'
        f'<div class="ft">一条消息也能走完；消息越多，图谱越像一张网。</div>'
        f"</div>",
        unsafe_allow_html=True,
    )


def next_step(text: str, hint: str = "") -> None:
    """页脚上方一句「下一步」：说明性文字，不做成按钮（按钮会改变控件顺序）。"""
    st.markdown(
        f'<div class="cf-next cf-line"{_line_attr()}><span class="k">下一步</span>'
        f'<span class="t">{esc(text)}</span>'
        f'{f"<span class=h>{esc(hint)}</span>" if hint else ""}</div>',
        unsafe_allow_html=True,
    )


def sidebar_journey(done: int, total: int, label: str) -> None:
    """侧栏一行进度：走了几步、下一步做什么。侧栏只放文字，不放控件。"""
    st.markdown(
        f'<div class="cf-journey"><span class="k">起步 {done}/{total}</span>'
        f'<span class="t">{esc(label)}</span></div>',
        unsafe_allow_html=True,
    )


def footer_reading(settings: Settings, version: str, page: str = "") -> None:
    """页脚读数条：一行等宽事实，不占正文。"""
    parts = [
        f"PYTHON {settings.python_version}",
        f"SQLITE · {settings.db_path}",
        f"MODE {settings.effective_mode.upper()}",
        "离线运行 · 内容不出本机",
    ]
    items = "".join(f"<span>{esc(p)}</span>" for p in parts)
    right = f"CF / {esc(page)} / V{esc(version)}" if page else f"CF / V{esc(version)}"
    st.markdown(
        f'<div class="cf-foot">{items}<span class="r">{right}</span></div>',
        unsafe_allow_html=True,
    )


# ── 审核动效：盖章 / 划掉，只播一次 ─────────────────────────────────
_PENDING = "cf_pending_mark"


def mark_put(claim_id: str, kind: str) -> None:
    """声明「这一条刚刚被改过」，下一次渲染时演一次盖章/划掉。"""
    st.session_state[_PENDING] = {"id": claim_id, "kind": kind}


def take_mark(claim_id: str) -> str:
    """这条候选刚刚被审过吗？返回 "ok"（采纳）/ "no"（驳回）/ ""（没动过）。

    取走即失效，避免每次 rerun 都重播一遍盖章动画。
    """
    pending = st.session_state.get(_PENDING)
    if pending and pending.get("id") == claim_id:
        st.session_state[_PENDING] = None
        return pending.get("kind") or "ok"
    return ""
