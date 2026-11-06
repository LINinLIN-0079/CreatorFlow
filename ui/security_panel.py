"""侧栏「保密与出网」面板：把「数据不出本机」变成当场能看的东西。

甲方市场部的采购会问同一句话：「你怎么证明它没把我的资料发出去？」
这个面板就是答案——不是配置项，是本次运行的流水账。

三件事：
1. **完全本机**开关：打开后，非本机地址的请求在出口处被拦下并计数（`services.net_audit`
   的守卫），不是提示、不是灰掉输入框，是发不出去。
2. **出网流水**：本次运行共几次请求，其中几次出了本机、发到哪些域名。全本机模型
   且不开检索时，这里应当一直是「0 次出网」。
3. **导出前脱敏**：把电话/证件/邮箱/客户名换成占位符，并另外落一份反查表。

面板不放进 expander：收起会回收 widget 状态，开关看起来会「自己弹回去」。
"""

from __future__ import annotations

import streamlit as st

from services import net_audit

LOCK_KEY = "cf_local_only"
REDACT_KEY = "cf_redact_export"
TERMS_KEY = "cf_redact_terms"


def local_only() -> bool:
    """「完全本机」是否锁定。别的模块只读这个函数，不直接碰 key。"""
    return bool(st.session_state.get(LOCK_KEY, False))


def redact_enabled() -> bool:
    """导出是否脱敏。默认开——甲方默认更愿意多藏一点。"""
    return bool(st.session_state.get(REDACT_KEY, True))


def redact_terms() -> tuple[str, ...]:
    raw = str(st.session_state.get(TERMS_KEY) or "")
    return tuple(part.strip() for part in raw.replace("，", ",").replace("\n", ",").split(",") if part.strip())


def _badge(summary: net_audit.Summary, locked: bool) -> str:
    if summary.zero_outbound and summary.blocked == 0:
        return "0 次出网"
    if summary.zero_outbound and summary.blocked:
        return f"0 次出网 · 已拦下 {summary.blocked} 次"
    return f"{summary.outbound} 次出网"


def render_panel() -> None:
    summary = net_audit.summary()
    locked = local_only()
    # 脱敏默认开：st.toggle 不给 value 时默认是关，这里先把默认值塞进 state。
    st.session_state.setdefault(REDACT_KEY, True)

    st.divider()
    st.markdown(
        '<div class="cf-flabel" style="margin:.2rem 0 .35rem">保密与出网 · 本次运行</div>',
        unsafe_allow_html=True,
    )

    zero = summary.zero_outbound and summary.blocked == 0
    tone = "cf-net-ok" if zero else "cf-net-warn"
    detail = "全部请求都发往本机（127.0.0.1），没有任何一个字节离开这台电脑。"
    if not zero and summary.zero_outbound:
        detail = f"没有请求发出去；另有 {summary.blocked} 次出网尝试被「完全本机」拦下。"
    elif not zero:
        hosts = "、".join(f"{host}（{n}）" for host, n in summary.hosts if not net_audit.is_local_host(host))
        detail = f"有请求发往外部服务：{hosts or '见下方明细'}。关掉云端模型与检索才能到 0。"
    st.markdown(
        f'<div class="cf-net {tone}"><b>{_badge(summary, locked)}</b>'
        f"<span>{detail}</span></div>",
        unsafe_allow_html=True,
    )

    if summary.total:
        rows = "".join(
            f'<div class="cf-net-row"><span>{kind}</span><b>{host or "（未识别）"}</b>'
            f'<span>{n} 次</span></div>'
            for (host, n), kind in _host_rows(summary)
        )
        st.markdown(f'<div class="cf-net-list">{rows}</div>', unsafe_allow_html=True)

    # 开关放表单外 + on_change 立即生效：改了就要马上影响下一次请求
    st.toggle(
        "完全本机（禁止任何外发）",
        key=LOCK_KEY,
        help=(
            "打开后：云端模型与联网检索的请求会在发出前被拦下并计数。"
            "要用本机模型请先在下面「模型连接」里点「切到本机」。"
        ),
    )
    if locked:
        st.caption("已锁定：外部地址一律发不出去。要用云端模型，先关掉这个开关。")

    st.toggle(
        "导出前脱敏",
        key=REDACT_KEY,
        help="把电话、证件、邮箱、IP、长数字单号换成占位符，另存一份反查表到导出目录。",
    )
    if redact_enabled():
        st.text_input(
            "额外要隐藏的词（逗号分隔，可不填）",
            key=TERMS_KEY,
            placeholder="客户名、项目代号、内部编号",
            help="按原样整词替换成〔词N〕；少于 2 个字的词会被忽略，避免误伤。",
        )


def _host_rows(summary: net_audit.Summary) -> list[tuple[tuple[str, int], str]]:
    """把「域名 → 次数」配上它主要是什么用途，方便一眼看懂。"""
    kinds: dict[str, str] = {}
    for entry in net_audit.entries():
        kinds.setdefault(entry.host, "模型" if entry.kind == "llm" else "检索")
    return [(item, kinds.get(item[0], "请求")) for item in summary.hosts]
