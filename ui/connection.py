"""会话级「模型连接」面板。

为什么不是 `.env` 输入框：
`.env` 是**部署者**的配置，改一次要重启；而评委/老师只是想"现场试一下"。
所以这里给的是一条**只在本次会话生效**的通路：

    面板填 key → 存进 st.session_state → 用 dataclasses.replace 造一个临时 Settings
    → 全应用改用这个 Settings → 关掉浏览器标签，key 就没了

落盘的三条禁令（都由本文件保证）：
1. 不写 `.env`、不写数据库、不写日志——key 只在内存里；
2. 日志与错误文案统一走 `redact()`（由 `config.logging_conf` 提供）；
3. 界面上永远只显示遮码（`sk-…abcd`），不回显原值。

分层：本文件属于 `ui/`，**不 import** `services.llm_client`，
只经 `services.llm_factory` 拿客户端、经 `services.llm_probe` 做自检。
"""

from __future__ import annotations

from dataclasses import replace

import streamlit as st

from config.settings import Settings
from services.llm_factory import build_llm
from services.llm_probe import ProbeResult, mask_key, probe_connection

__all__ = [
    "SESSION_KEY",
    "clear_session",
    "effective_settings",
    "mode_caption",
    "render_panel",
    "session_source",
]

SESSION_KEY = "cf_session_api_key"
SESSION_BASE_URL = "cf_session_base_url"
SESSION_MODEL = "cf_session_model"
SESSION_PROBE = "cf_session_probe"

_WIDGET_KEY = "cf_key_input"
_WIDGET_BASE = "cf_base_input"
_WIDGET_MODEL = "cf_model_input"


# ---------------------------------------------------------------- 设置合成

def effective_settings(base: Settings) -> Settings:
    """把会话里的覆盖项叠到 env 设置上；没有覆盖就原样返回（不复制）。

    有会话密钥时**模式一并切成 live**——否则用户填了 key 却还在 mock 里，
    界面显示"已配密钥但模式不是 live"，那是最让人困惑的一种状态。
    """
    key = (st.session_state.get(SESSION_KEY) or "").strip()
    base_url = (st.session_state.get(SESSION_BASE_URL) or base.base_url).strip()
    model = (st.session_state.get(SESSION_MODEL) or base.model).strip()
    if not key and base_url == base.base_url and model == base.model:
        return base
    llm_mode = "live" if key else base.llm_mode
    return replace(base, api_key=key, base_url=base_url, model=model, llm_mode=llm_mode)


def session_source(base: Settings, effective: Settings) -> str:
    """密钥来源：env / 会话 / 无。用于界面上说清"这个 key 是哪来的"。"""
    if effective.api_key and effective.api_key != base.api_key:
        return "本次会话"
    if effective.api_key:
        return "环境变量"
    return "无"


def mode_caption(base: Settings, effective: Settings) -> str:
    """侧栏那行"模式 + 来源"，让 mock/live 的切换原因一眼可见。"""
    source = session_source(base, effective)
    if effective.effective_mode == "live":
        return f"模式：`live`（密钥来自{source}）"
    if source == "本次会话" or source == "环境变量":
        return f"模式：`{effective.effective_mode}`（已配密钥但模式不是 live）"
    return f"模式：`{effective.effective_mode}`（未配置密钥）"


# ---------------------------------------------------------------- 回调

def clear_session() -> None:
    """清掉会话密钥，并让输入框回到 env 默认值（否则下次打开又看到旧值）。"""
    for key in (SESSION_KEY, SESSION_BASE_URL, SESSION_MODEL, SESSION_PROBE):
        st.session_state.pop(key, None)
    for key in (_WIDGET_KEY, _WIDGET_BASE, _WIDGET_MODEL):
        st.session_state.pop(key, None)


def _apply() -> None:
    key = (st.session_state.get(_WIDGET_KEY) or "").strip()
    base_url = (st.session_state.get(_WIDGET_BASE) or "").strip()
    model = (st.session_state.get(_WIDGET_MODEL) or "").strip()
    if key:
        st.session_state[SESSION_KEY] = key
    else:
        st.session_state.pop(SESSION_KEY, None)
    st.session_state[SESSION_BASE_URL] = base_url
    st.session_state[SESSION_MODEL] = model
    st.session_state.pop(SESSION_PROBE, None)  # 换了参数，旧的自检结果作废


def _candidate_settings(base: Settings) -> Settings:
    """把"输入框里现在写着的东西"合成 Settings —— 供『测试连接』用，
    这样不必先点『应用』才能测。

    注意：有 key 时必须把 `llm_mode` 一并切成 live。否则 env 默认是 mock 时，
    `effective_mode` 会因为"模式不是 live"而回落到 mock，用户就会看到
    "明明填了 key 却说没填"——这正是第 3 条反馈的复现路径之一。
    """
    # 有会话密钥时回退到它：面板一旦收起，输入框就不在本轮渲染里，
    # Streamlit 会把它的 widget state 清掉——不兜底就会"明明刚点过应用，
    # 再点测试连接又说没填密钥"。
    key = (st.session_state.get(_WIDGET_KEY) or st.session_state.get(SESSION_KEY) or "").strip()
    base_url = (
        st.session_state.get(_WIDGET_BASE) or st.session_state.get(SESSION_BASE_URL) or base.base_url
    ).strip()
    model = (
        st.session_state.get(_WIDGET_MODEL) or st.session_state.get(SESSION_MODEL) or base.model
    ).strip()
    return replace(
        base,
        api_key=key,
        base_url=base_url,
        model=model,
        llm_mode="live" if key else base.llm_mode,
    )


# ---------------------------------------------------------------- 面板

def _show_probe(result: ProbeResult) -> None:
    if result.ok:
        st.success(result.message_zh)
    else:
        st.warning(result.message_zh)
        if result.error_class:
            st.caption(f"错误类型：`{result.error_class}`" + (f" · HTTP {result.http_status}" if result.http_status else ""))


def render_panel(base: Settings, effective: Settings) -> None:
    """在侧栏渲染连接面板。调用方负责已经处于 `with st.sidebar:` 里。"""
    # 先把输入框的初值塞进 session_state，再建 widget：
    # 同时给 `value=` 和 `key=` 会让 Streamlit 报警告（"default value + session state"）。
    st.session_state.setdefault(_WIDGET_KEY, st.session_state.get(SESSION_KEY, ""))
    st.session_state.setdefault(_WIDGET_BASE, base.base_url)
    st.session_state.setdefault(_WIDGET_MODEL, base.model)

    st.divider()
    st.markdown("**⚙️ 模型连接（本次会话）**")
    st.caption(mode_caption(base, effective))
    st.caption(
        "填入密钥即可在本机试真实模型：**只存在内存里**，不写 `.env`、不写数据库、不写日志；"
        "关掉标签页就失效。不填也能跑完整流程（离线演示模式）。"
    )

    # 面板**不放进 expander**：expander 收起时里面的 widget 不在本轮渲染里，
    # Streamlit 会把它们的值清掉——"填了 key、点了应用、再点测试连接又说没填"就是这么来的。
    #
    # 三个动作必须走**表单提交**：`st.text_input` 的值只在回车/失焦时提交给服务端，
    # 直接点普通按钮时服务端拿到的还是上一次的值（同一个 bug 的另一条路径）。
    with st.form("cf_connection_form", clear_on_submit=False, border=False):
        st.text_input(
            "API Key",
            type="password",
            key=_WIDGET_KEY,
            placeholder="sk-...（或任何 OpenAI 兼容服务的 key）",
            help="只用于本会话；清空并提交即回到离线演示模式。",
        )
        st.text_input(
            "接口地址",
            key=_WIDGET_BASE,
            help="OpenAI 兼容的 base_url，例如 https://api.deepseek.com/v1",
        )
        st.text_input(
            "模型名",
            key=_WIDGET_MODEL,
            help="例如 deepseek-chat；换成别的厂商时这里也要改。",
        )

        col_apply, col_test, col_clear = st.columns(3)
        col_apply.form_submit_button("应用", type="primary", width="stretch", on_click=_apply)
        test_clicked = col_test.form_submit_button("测试连接", width="stretch")
        clear_clicked = col_clear.form_submit_button("清除", width="stretch", on_click=clear_session)

    if clear_clicked:
        st.session_state[SESSION_PROBE] = None

    if test_clicked:
        candidate = _candidate_settings(base)
        if candidate.effective_mode != "live":
            st.session_state[SESSION_PROBE] = ProbeResult(
                ok=False,
                mode=candidate.effective_mode,
                message_zh="还没填密钥，当前是离线演示模式；填入密钥后可以测试连接。",
            )
        else:
            with st.spinner("正在发送一次最小请求…"):
                st.session_state[SESSION_PROBE] = probe_connection(candidate)

    result = st.session_state.get(SESSION_PROBE)
    if result is not None:
        _show_probe(result)

    if effective.api_key:
        st.caption(f"当前生效密钥：`{mask_key(effective.api_key)}`")
    if effective.effective_mode == "live":
        st.caption("生成时会真实调用模型并计费；失败会按超时/限流自动重试，最多 3 次。")
    else:
        st.caption("离线演示模式：生成的是固定样例，用来看清流程与校验闸门。")


def build_session_llm(settings: Settings):
    """给 `ui/runtime` 用的工厂包装（保持 ui 只依赖 services 的门面）。"""
    return build_llm(settings)
