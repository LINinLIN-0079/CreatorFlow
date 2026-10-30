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

三个模型位（对应"一个服务商往往同时提供文本模型与视觉模型"）：
- **主模型**：生成策略/文案用；可从 `GET /models` 拉取的真实清单里选，也能手填；
- **视觉模型**：读图用；默认跟随主模型，也可以单独指一个（例如 Flash 系列）；
- **检索服务**：联网查资料用；默认关闭，关闭时一切仍能离线跑完。

分层：本文件属于 `ui/`，**不 import** `services.llm_client`，
只经 `services.llm_factory` 拿客户端、经 `services.llm_probe` 做自检与拉清单。
"""

from __future__ import annotations

from dataclasses import replace

import streamlit as st

from config.settings import SEARCH_PROVIDERS, Settings
from services.llm_factory import build_llm
from services.llm_probe import ProbeResult, list_models, mask_key, probe_connection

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
SESSION_VISION_MODEL = "cf_session_vision_model"
SESSION_SEARCH_PROVIDER = "cf_session_search_provider"
SESSION_SEARCH_ENDPOINT = "cf_session_search_endpoint"
SESSION_PROBE = "cf_session_probe"
SESSION_MODEL_OPTIONS = "cf_session_model_options"
SESSION_MODEL_NOTE = "cf_session_model_note"

_WIDGET_KEY = "cf_key_input"
_WIDGET_BASE = "cf_base_input"
_WIDGET_MODEL_PICK = "cf_model_pick"
_WIDGET_MODEL = "cf_model_input"
_WIDGET_VISION_PICK = "cf_vision_pick"
_WIDGET_SEARCH_PROVIDER = "cf_search_provider"
_WIDGET_SEARCH_ENDPOINT = "cf_search_endpoint"

# 拉不到清单时的兜底选项：DeepSeek 官方这两代名字几乎不会变（V4 系列再加手填）。
# 预设只是"拉不到 /models 时的兜底"；清单优先来自服务商。`deepseek-flash` 是实测拉到的 id。
PRESET_MODELS = ("deepseek-chat", "deepseek-reasoner", "deepseek-flash")
CUSTOM_OPTION = "自定义…"
FOLLOW_MODEL = "跟随主模型"
SEARCH_LABELS = {
    "none": "关闭（不联网）",
    "deepseek": "DeepSeek 检索",
    "tavily": "Tavily 检索",
    "custom": "自定义端点",
}
_SEARCH_BY_LABEL = {label: key for key, label in SEARCH_LABELS.items()}


# ---------------------------------------------------------------- 设置合成

def effective_settings(base: Settings) -> Settings:
    """把会话里的覆盖项叠到 env 设置上；没有覆盖就原样返回（不复制）。

    有会话密钥时**模式一并切成 live**——否则用户填了 key 却还在 mock 里，
    界面显示"已配密钥但模式不是 live"，那是最让人困惑的一种状态。
    """
    key = (st.session_state.get(SESSION_KEY) or "").strip()
    base_url = (st.session_state.get(SESSION_BASE_URL) or base.base_url).strip()
    model = (st.session_state.get(SESSION_MODEL) or base.model).strip()
    vision_model = (st.session_state.get(SESSION_VISION_MODEL) or "").strip()
    provider = (st.session_state.get(SESSION_SEARCH_PROVIDER) or base.search_provider).strip()
    endpoint = (st.session_state.get(SESSION_SEARCH_ENDPOINT) or base.search_endpoint).strip()
    unchanged = (
        not key
        and base_url == base.base_url
        and model == base.model
        and not vision_model
        and provider == base.search_provider
        and endpoint == base.search_endpoint
    )
    if unchanged:
        return base
    llm_mode = "live" if key else base.llm_mode
    return replace(
        base,
        api_key=key,
        base_url=base_url,
        model=model,
        vision_model=vision_model,
        llm_mode=llm_mode,
        search_provider=provider,
        search_endpoint=endpoint,
        search_api_key=base.search_api_key or key,
    )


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
    if source in ("本次会话", "环境变量"):
        return f"模式：`{effective.effective_mode}`（已配密钥但模式不是 live）"
    return f"模式：`{effective.effective_mode}`（未配置密钥）"


# ---------------------------------------------------------------- 回调

def clear_session() -> None:
    """清掉会话密钥，并让输入框回到 env 默认值（否则下次打开又看到旧值）。"""
    for key in (
        SESSION_KEY,
        SESSION_BASE_URL,
        SESSION_MODEL,
        SESSION_VISION_MODEL,
        SESSION_SEARCH_PROVIDER,
        SESSION_SEARCH_ENDPOINT,
        SESSION_PROBE,
        SESSION_MODEL_OPTIONS,
        SESSION_MODEL_NOTE,
    ):
        st.session_state.pop(key, None)
    for key in (
        _WIDGET_KEY,
        _WIDGET_BASE,
        _WIDGET_MODEL_PICK,
        _WIDGET_MODEL,
        _WIDGET_VISION_PICK,
        _WIDGET_SEARCH_PROVIDER,
        _WIDGET_SEARCH_ENDPOINT,
    ):
        st.session_state.pop(key, None)


def _apply() -> None:
    key = (st.session_state.get(_WIDGET_KEY) or "").strip()
    base_url = (st.session_state.get(_WIDGET_BASE) or "").strip()
    pick = st.session_state.get(_WIDGET_MODEL_PICK) or ""
    model = (
        st.session_state.get(_WIDGET_MODEL) if pick == CUSTOM_OPTION else pick
    ) or ""
    vision = st.session_state.get(_WIDGET_VISION_PICK) or ""
    provider_label = st.session_state.get(_WIDGET_SEARCH_PROVIDER) or SEARCH_LABELS["none"]
    endpoint = (st.session_state.get(_WIDGET_SEARCH_ENDPOINT) or "").strip()

    if key:
        st.session_state[SESSION_KEY] = key
    else:
        st.session_state.pop(SESSION_KEY, None)
    st.session_state[SESSION_BASE_URL] = base_url
    st.session_state[SESSION_MODEL] = model.strip()
    st.session_state[SESSION_VISION_MODEL] = "" if vision == FOLLOW_MODEL else vision.strip()
    st.session_state[SESSION_SEARCH_PROVIDER] = _SEARCH_BY_LABEL.get(provider_label, "none")
    st.session_state[SESSION_SEARCH_ENDPOINT] = endpoint
    st.session_state.pop(SESSION_PROBE, None)  # 换了参数，旧的自检结果作废


def _candidate_settings(base: Settings) -> Settings:
    """把"面板里现在写着的东西"合成 Settings —— 供『测试连接 / 刷新模型』用，
    这样不必先点『应用』才能测。

    注意：有 key 时必须把 `llm_mode` 一并切成 live。否则 env 默认是 mock 时，
    `effective_mode` 会因为"模式不是 live"而回落到 mock，用户就会看到
    "明明填了 key 却说没填"——这正是用户反馈里第 3 条的复现路径之一。
    """
    # 有会话值时回退到它：widget 在某一轮没被渲染时 Streamlit 会清掉它的 state，
    # 不兜底就会"刚点过应用，再点测试连接又说没填密钥"。
    key = (st.session_state.get(_WIDGET_KEY) or st.session_state.get(SESSION_KEY) or "").strip()
    base_url = (
        st.session_state.get(_WIDGET_BASE) or st.session_state.get(SESSION_BASE_URL) or base.base_url
    ).strip()
    pick = st.session_state.get(_WIDGET_MODEL_PICK) or st.session_state.get(SESSION_MODEL) or base.model
    if pick == CUSTOM_OPTION:
        pick = st.session_state.get(_WIDGET_MODEL) or st.session_state.get(SESSION_MODEL) or base.model
    vision = st.session_state.get(_WIDGET_VISION_PICK) or st.session_state.get(SESSION_VISION_MODEL) or ""
    provider_label = st.session_state.get(_WIDGET_SEARCH_PROVIDER)
    provider = (
        _SEARCH_BY_LABEL.get(provider_label, base.search_provider)
        if provider_label
        else st.session_state.get(SESSION_SEARCH_PROVIDER, base.search_provider)
    )
    endpoint = (
        st.session_state.get(_WIDGET_SEARCH_ENDPOINT)
        or st.session_state.get(SESSION_SEARCH_ENDPOINT)
        or base.search_endpoint
    ).strip()
    return replace(
        base,
        api_key=key,
        base_url=base_url,
        model=str(pick).strip(),
        vision_model="" if vision == FOLLOW_MODEL else str(vision).strip(),
        llm_mode="live" if key else base.llm_mode,
        search_provider=provider,
        search_endpoint=endpoint,
        search_api_key=(base.search_api_key or st.session_state.get(SESSION_SEARCH_KEY_FALLBACK) or key),
    )


# 检索专用 key 没做输入框（多数网关与模型共用同一个 key），保留这个名字是为了让
# `_candidate_settings` 能读到它而不用改调用方。
SESSION_SEARCH_KEY_FALLBACK = "cf_session_search_key"


# ---------------------------------------------------------------- 面板

def _model_options(base: Settings, current: str) -> list[str]:
    """下拉选项 = 拉到的真实清单 + 预设 + 当前值（去重保序）。"""
    options: list[str] = []
    for item in st.session_state.get(SESSION_MODEL_OPTIONS) or ():
        if item and item not in options:
            options.append(item)
    for item in (*PRESET_MODELS, current, base.model):
        if item and item not in options:
            options.append(item)
    return options


def _show_probe(result: ProbeResult) -> None:
    if result.ok:
        st.success(result.message_zh)
    else:
        st.warning(result.message_zh)
        if result.error_class:
            st.caption(f"错误类型：`{result.error_class}`" + (f" · HTTP {result.http_status}" if result.http_status else ""))


def _pick_model() -> None:
    """主模型下拉：选完立刻写进会话（选了「自定义…」就先不动，等文本框里填）。"""
    pick = st.session_state.get(_WIDGET_MODEL_PICK) or ""
    if pick and pick != CUSTOM_OPTION:
        st.session_state[SESSION_MODEL] = pick


def _pick_vision() -> None:
    """视觉模型下拉：选「跟随主模型」就清空，让 Settings 自己回落到主模型。"""
    pick = st.session_state.get(_WIDGET_VISION_PICK) or FOLLOW_MODEL
    st.session_state[SESSION_VISION_MODEL] = "" if pick == FOLLOW_MODEL else pick


def _pick_provider() -> None:
    """检索服务下拉：选完立刻生效，不需要点「应用」。"""
    label = st.session_state.get(_WIDGET_SEARCH_PROVIDER) or SEARCH_LABELS["none"]
    provider = _SEARCH_BY_LABEL.get(label, "none")
    st.session_state[SESSION_SEARCH_PROVIDER] = provider
    if provider == "none":
        st.session_state[SESSION_SEARCH_ENDPOINT] = ""


def _status_line(base: Settings) -> str:
    """一句话说清"现在到底用的是什么"，省得人在面板与页面之间来回猜。"""
    live = effective_settings(base)
    if not live.api_key:
        mode = "mock（未配置密钥）"
    elif base.api_key and live.api_key == base.api_key:
        mode = "live（密钥来自 .env）"
    else:
        mode = "live（密钥来自本次会话）"
    vision = live.vision_model or live.effective_vision_model
    search = (
        f"已开启（{live.search_provider} · {live.search_endpoint_resolved}）"
        if live.search_enabled
        else "关闭"
    )
    return f"当前生效 · 模式 {mode} · 生成用 `{live.model}` · 读图用 `{vision}` · 检索 {search}"


def render_panel(base: Settings, effective: Settings) -> None:
    """在侧栏渲染连接面板。调用方负责已经处于 `with st.sidebar:` 里。"""
    # 先把输入框的初值塞进 session_state，再建 widget：
    # 同时给 `value=` 和 `key=` 会让 Streamlit 报警告（"default value + session state"）。
    effective_model = effective.model
    options = _model_options(base, effective_model)
    st.session_state.setdefault(_WIDGET_KEY, st.session_state.get(SESSION_KEY, ""))
    st.session_state.setdefault(_WIDGET_BASE, base.base_url)
    st.session_state.setdefault(
        _WIDGET_MODEL_PICK,
        effective_model if effective_model in options else CUSTOM_OPTION,
    )
    st.session_state.setdefault(_WIDGET_MODEL, effective_model)
    st.session_state.setdefault(_WIDGET_VISION_PICK, effective.vision_model or FOLLOW_MODEL)
    st.session_state.setdefault(
        _WIDGET_SEARCH_PROVIDER,
        SEARCH_LABELS.get(effective.search_provider, SEARCH_LABELS["none"]),
    )
    st.session_state.setdefault(_WIDGET_SEARCH_ENDPOINT, effective.search_endpoint)

    st.divider()
    st.markdown(
        '<div style="font-size:11px;letter-spacing:.02em;color:var(--cf-muted);'
        'margin:.85rem 0 .4rem">模型连接 · 本次会话</div>',
        unsafe_allow_html=True,
    )
    st.caption(mode_caption(base, effective))
    st.caption(
        "填入密钥即可在本机试真实模型：**只存在内存里**，不写 `.env`、不写数据库、不写日志；"
        "关掉标签页就失效。不填也能跑完整流程（离线演示模式）。"
    )

    # 面板**不放进 expander**：expander 收起时里面的 widget 不在本轮渲染里，
    # Streamlit 会把它们的值清掉——"填了 key、点了应用、再点测试连接又说没填"就是这么来的。
    #
    # 分工（用户实测教出来的一课）：
    # - **下拉框放在表单外**：选完立刻生效，不需要点「应用」。用户选了「DeepSeek 检索」
    #   却没点应用、于是①页一直说"检索未开启"，就是当时把它们也塞进表单的后果。
    # - **文本框放在表单里**：`st.text_input` 的值只在回车/失焦时提交给服务端，
    #   普通按钮点下去拿到的还是上一次的值，必须靠表单提交。
    st.selectbox(
        "主模型（生成用）",
        [*_model_options(base, effective_model), CUSTOM_OPTION],
        key=_WIDGET_MODEL_PICK,
        on_change=_pick_model,
        help="选完立刻生效。清单优先来自服务商 /models，也可以选「自定义…」手填。",
    )
    st.selectbox(
        "视觉模型（读图用）",
        [FOLLOW_MODEL, *_model_options(base, effective.effective_vision_model)],
        key=_WIDGET_VISION_PICK,
        on_change=_pick_vision,
        help="导入图片时用这个模型识别；不确定就选「跟随主模型」。",
    )
    st.markdown(
        '<div class="cf-flabel">联网检索（可选） · 关闭时用「粘贴资料」照样能跑完整流程</div>',
        unsafe_allow_html=True,
    )
    st.selectbox(
        "检索服务",
        [SEARCH_LABELS[key] for key in ("none", *[p for p in SEARCH_PROVIDERS if p != "none"])],
        key=_WIDGET_SEARCH_PROVIDER,
        on_change=_pick_provider,
        help="选完立刻生效；端点留空会用服务商默认地址。",
    )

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
        # 常驻但禁用，而不是"选自定义才出现"：widget 在两次 rerun 之间增删，
        # 会让前端做节点替换——浏览器开着整页翻译时这一步最容易炸成 removeChild。
        st.text_input(
            "自定义模型名（选「自定义…」时生效）",
            key=_WIDGET_MODEL,
            placeholder="例如 deepseek-chat",
            disabled=st.session_state.get(_WIDGET_MODEL_PICK) != CUSTOM_OPTION,
        )
        # 同理常驻：检索关掉时它只是灰着，不下线
        st.text_input(
            "检索端点（留空用默认地址）",
            key=_WIDGET_SEARCH_ENDPOINT,
            placeholder="留空用服务的默认地址",
            disabled=st.session_state.get(_WIDGET_SEARCH_PROVIDER) == SEARCH_LABELS["none"],
        )
        st.caption("上面两个输入框改完点「应用」；下拉框是选完就生效，不用点。")

        # 侧栏很窄，四个按钮挤在一行会把中文标签截成"应…/测…"（用户实测反馈过这个问题）。
        # 拆成两行两列，每个按钮约半个侧栏宽，中文标签能完整显示。
        col_apply, col_test = st.columns(2)
        col_apply.form_submit_button("应用", type="primary", width="stretch", on_click=_apply)
        test_clicked = col_test.form_submit_button("测试连接", width="stretch")
        col_refresh, col_clear = st.columns(2)
        refresh_clicked = col_refresh.form_submit_button("刷新模型", width="stretch")
        clear_clicked = col_clear.form_submit_button("清除", width="stretch", on_click=clear_session)

    if clear_clicked:
        st.session_state[SESSION_PROBE] = None

    st.caption(_status_line(base))

    if refresh_clicked:
        candidate = _candidate_settings(base)
        if not candidate.api_key:
            st.session_state[SESSION_MODEL_NOTE] = "先填密钥，才能拉取该服务商的模型清单。"
        else:
            with st.spinner("正在拉取模型列表…"):
                ids, note = list_models(candidate)
            if ids:
                st.session_state[SESSION_MODEL_OPTIONS] = ids
                st.session_state[SESSION_MODEL_NOTE] = f"拉到 {len(ids)} 个模型：{'、'.join(ids[:6])}"
                # 下拉框的选项在本次渲染时已经定好，必须重跑一次才会出现新清单。
                st.rerun()
            else:
                st.session_state[SESSION_MODEL_NOTE] = note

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

    note = st.session_state.get(SESSION_MODEL_NOTE)
    if note:
        st.caption(note)

    result = st.session_state.get(SESSION_PROBE)
    if result is not None:
        _show_probe(result)

    if effective.api_key:
        st.caption(f"当前生效密钥：`{mask_key(effective.api_key)}`")
    if effective.effective_mode == "live":
        st.caption(
            f"生成用 `{effective.model}` · 读图用 `{effective.effective_vision_model}`；"
            "真实调用会计费，失败按超时/限流自动重试。"
        )
    else:
        st.caption("离线演示模式：生成的是固定样例，用来看清流程与校验闸门。")


def build_session_llm(settings: Settings):
    """给 `ui/runtime` 用的工厂包装（保持 ui 只依赖 services 的门面）。"""
    return build_llm(settings)
