"""「保密与出网」这一块的渲染：把"数据不出本机"变成当场能看的东西。

这块从侧栏搬到了设置页（布局：`ui/settings_page.py`），所以这里只负责**事实展示**，
不再放开关——开关属于偏好设置，统一在设置页保存。

三件事：
1. **出网流水**：本次运行共几次请求，其中几次出了本机、发到哪些域名、用途是什么；
   全本机模型不开云端模型时，这里应当一直是「0 次出网」。
2. **完全本机**的当前状态（值本身存在 `services.preferences`，由设置页写）；
3. **导出脱敏**的当前状态：命中过多少次，反查表落在哪里。

`net_audit` 的守卫仍然挂在 `services/llm_client` 的唯一出口上，这里只读不写。
"""

from __future__ import annotations

import streamlit as st

from services import net_audit
from ui.components import esc


def badge(summary: net_audit.Summary) -> str:
    if summary.zero_outbound and summary.blocked == 0:
        return "0 次出网"
    if summary.zero_outbound and summary.blocked:
        return f"0 次出网 · 已拦下 {summary.blocked} 次"
    return f"{summary.outbound} 次出网"


def summary_line(summary: net_audit.Summary) -> str:
    zero = summary.zero_outbound and summary.blocked == 0
    if zero:
        return "全部请求都发往本机（127.0.0.1），没有任何一个字节离开这台电脑。"
    if summary.zero_outbound:
        return f"没有请求发出去；另有 {summary.blocked} 次出网尝试被「完全本机」拦下。"
    hosts = "、".join(
        f"{host}（{n}）" for host, n in summary.hosts if not net_audit.is_local_host(host)
    )
    return f"有请求发往外部服务：{hosts or '见下方明细'}。只有关掉云端模型才能到 0。"


def render_audit_block(*, locked: bool, redact_on: bool, term_count: int) -> None:
    """设置页「04 隐私与出网」的事实区。开关在调用方渲染。"""
    summary = net_audit.summary()
    zero = summary.zero_outbound and summary.blocked == 0
    tone = "cf-net-ok" if zero else "cf-net-warn"
    st.markdown(
        f'<div class="cf-net {tone}"><b>{badge(summary)}</b>'
        f"<span>{summary_line(summary)}</span></div>",
        unsafe_allow_html=True,
    )

    if summary.total:
        # host 来自用户自填的 base_url，进 HTML 前必须转义：
        # 否则一个形如 <img onerror=…> 的"域名"就能在这块面板里执行脚本。
        rows = "".join(
            f'<div class="cf-net-row"><span>{esc(kind)}</span>'
            f'<b>{esc(host) or "（未识别）"}</b>'
            f"<span>{n} 次</span></div>"
            for (host, n), kind in _host_rows(summary)
        )
        st.markdown(f'<div class="cf-net-list">{rows}</div>', unsafe_allow_html=True)
    else:
        st.caption("本次运行还没有发出过任何请求。")

    st.caption(
        f"完全本机：{'已锁定（外发会被拦下）' if locked else '未开启'}"
        f"　·　导出脱敏：{'开启' if redact_on else '关闭'}"
        + (f"（自定义词 {term_count} 个）" if term_count else "")
    )


def _host_rows(summary: net_audit.Summary) -> list[tuple[tuple[str, int], str]]:
    """把「域名 → 次数」配上它主要是什么用途，方便一眼看懂。"""
    kinds: dict[str, str] = {}
    for entry in net_audit.entries():
        kinds.setdefault(entry.host, "模型" if entry.kind == "llm" else "其他")
    return [(item, kinds.get(item[0], "请求")) for item in summary.hosts]
