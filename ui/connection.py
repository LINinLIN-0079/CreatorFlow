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

一个模型位：
- **主模型**：抽实体与关系用；可从 `GET /models` 拉取的真实清单里选，也能手填。

分层：本文件属于 `ui/`，**不 import** `services.llm_client`，
只经 `services.llm_factory` 拿客户端、经 `services.llm_probe` 做自检与拉清单。
"""

from __future__ import annotations

from dataclasses import replace
from urllib.parse import urlsplit

import streamlit as st

from config.providers import get_provider, provider_choices
from config.settings import SEARCH_PROVIDERS, Settings
from services.llm_factory import build_llm
from services.llm_probe import (
    LOCAL_DEFAULT_BASE_URL,
    LOCAL_DEFAULT_MODELS,
    LocalEngineProbe,
    ProbeResult,
    list_models,
    mask_key,
    probe_connection,
    probe_local_engine,
)

__all__ = [
    "LOCAL_BASE_URL",
    "LOCAL_KEY",
    "LOCAL_MODEL",
    "SESSION_KEY",
    "apply_local_preset",
    "clear_session",
    "detect_local_engine",
    "effective_settings",
    "mode_caption",
    "render_panel",
    "session_source",
]

SESSION_KEY = "cf_session_api_key"
SESSION_BASE_URL = "cf_session_base_url"
SESSION_MODEL = "cf_session_model"
SESSION_VISION_MODEL = "cf_session_vision_model"
# 服务商档案 key：决定地址补全、可选参数与认证头。存会话里，不落盘。
SESSION_PROVIDER = "cf_session_llm_provider"
SESSION_SEARCH_PROVIDER = "cf_session_search_provider"
SESSION_SEARCH_ENDPOINT = "cf_session_search_endpoint"
# 检索专用密钥：**只存本会话**，绝不落盘；与对话密钥分开，检索永不复用它。
SESSION_SEARCH_KEY = "cf_session_search_key"
SESSION_PROBE = "cf_session_probe"
SESSION_MODEL_OPTIONS = "cf_session_model_options"
SESSION_MODEL_NOTE = "cf_session_model_note"
# 本地模型的三个开关：与 `start_local.bat` 里写进环境变量的是同一组，
# 只是这里只作用于本次会话（评委现场点一下就能试，不用改文件、不用重启）。
SESSION_NO_THINK = "cf_session_no_think"
SESSION_JSON_SCHEMA = "cf_session_json_schema"
SESSION_ATTACH_SOURCES = "cf_session_attach_sources"
SESSION_LOCAL_PROBE = "cf_session_local_probe"
# 超时与重试上限：自建大模型常要 30–60s，写死 30 会让人误以为"模型坏了"。
# 存会话（不落盘），默认值来自 .env；改了立刻生效，下一次请求就用新值。
SESSION_TIMEOUT = "cf_session_timeout"
SESSION_ATTEMPTS = "cf_session_attempts"
_FLAG_FIELDS = {
    SESSION_NO_THINK: "no_think",
    SESSION_JSON_SCHEMA: "json_schema",
    SESSION_ATTACH_SOURCES: "attach_sources",
}

# 一键切到本机：地址、模型名与 `start_local.bat` 保持同一套口径。
LOCAL_BASE_URL = LOCAL_DEFAULT_BASE_URL
LOCAL_KEY = "ollama"  # Ollama 不校验密钥，但本项目要求非空才进 live
LOCAL_MODEL = LOCAL_DEFAULT_MODELS[0]

_WIDGET_KEY = "cf_key_input"
_WIDGET_BASE = "cf_base_input"
_WIDGET_PROVIDER = "cf_provider_pick"
_WIDGET_MODEL_PICK = "cf_model_pick"
_WIDGET_MODEL = "cf_model_input"
_WIDGET_VISION_PICK = "cf_vision_pick"
_WIDGET_SEARCH_PROVIDER = "cf_search_provider"
_WIDGET_SEARCH_ENDPOINT = "cf_search_endpoint"
_WIDGET_SEARCH_KEY = "cf_search_key_input"
_WIDGET_TIMEOUT = "cf_timeout_input"
_WIDGET_ATTEMPTS = "cf_attempts_input"

# 拉不到清单时的兜底选项：DeepSeek 官方这两代名字几乎不会变（V4 系列再加手填），
# 本机 Ollama 只放**一个**推荐名字——它永远不该依赖「拉清单」才出现，
# 因为用它的时候网络可能根本不通。`deepseek-flash` 是实测拉到的 id。
#
# 为什么不把 `LOCAL_DEFAULT_MODELS` 全塞进来（审计 F-27 同批收尾时修的）：
# 本机只装了 `qwen3-8b-local:latest`，下拉里却列着 `qwen3:8b`、`qwen3:4b`，
# 选了就 404。清单能拉到就用真实清单（`_model_options` 已经把探测结果放最前），
# 拉不到就只给这一个已知可用的名字，不编。
PRESET_MODELS = ("deepseek-chat", "deepseek-reasoner", "deepseek-flash", LOCAL_MODEL)
CUSTOM_OPTION = "自定义…"
FOLLOW_MODEL = "跟随主模型"
SEARCH_LABELS = {
    "none": "关闭（不联网）",
    "deepseek": "DeepSeek 检索",
    "tavily": "Tavily 检索",
    "custom": "自定义端点",
}
_SEARCH_BY_LABEL = {label: key for key, label in SEARCH_LABELS.items()}

# 服务商下拉的 label ↔ key。用 label 是因为 Streamlit 的 selectbox 需要人话选项；
# key 才是写进 Settings 的值（`auto`/`zhipu`/`siliconflow`…）。
_PROVIDER_LABELS: dict[str, str] = {
    profile.key: profile.label for profile in provider_choices()
}
_PROVIDER_BY_LABEL: dict[str, str] = {
    profile.label: profile.key for profile in provider_choices()
}


# ---------------------------------------------------------------- 设置合成

def _flag_overrides() -> dict[str, bool]:
    """会话里的三个本地模型开关覆盖项（没设过的不参与 replace）。"""
    overrides: dict[str, bool] = {}
    for session_key, field in _FLAG_FIELDS.items():
        value = st.session_state.get(session_key)
        if value is not None:
            overrides[field] = bool(value)
    return overrides


def effective_settings(base: Settings, stored: str = "") -> Settings:
    """把会话里的覆盖项叠到 env 设置上；没有覆盖就原样返回（不复制）。

    `stored` 是"本机记住"的密钥（`data/credentials.json`）。优先级：
    **本次会话输入 → 环境变量 / .env → 本机保存**。环境变量优先于保存的文件，
    因为 `.env` 是部署者的显式配置；现场临时填的 key 又该压过它。

    有会话密钥时**模式一并切成 live**——否则用户填了 key 却还在 mock 里，
    界面显示"已配密钥但模式不是 live"，那是最让人困惑的一种状态。

    "本机记住"的 key 同样切 live，但只在**没有环境变量 key**时：
    否则用户明明保存了密钥，还得去改 `.env` 才能真用上，等于设了个死开关。
    若 `.env` 自己配了 key，则以 `.env` 的模式为准（部署者的显式配置优先）。
    """
    session_key = (st.session_state.get(SESSION_KEY) or "").strip()
    key = session_key or base.api_key or stored
    base_url = (st.session_state.get(SESSION_BASE_URL) or base.base_url).strip()
    model = (st.session_state.get(SESSION_MODEL) or base.model).strip()
    vision_model = (st.session_state.get(SESSION_VISION_MODEL) or "").strip()
    provider_key = (st.session_state.get(SESSION_PROVIDER) or base.llm_provider).strip()
    provider = (st.session_state.get(SESSION_SEARCH_PROVIDER) or base.search_provider).strip()
    endpoint = (st.session_state.get(SESSION_SEARCH_ENDPOINT) or base.search_endpoint).strip()
    search_key = (st.session_state.get(SESSION_SEARCH_KEY) or "").strip()
    timeout = st.session_state.get(SESSION_TIMEOUT)
    attempts = st.session_state.get(SESSION_ATTEMPTS)
    timeout_s = _clamp(int(timeout), 1, 600) if timeout else base.timeout_s
    max_attempts = _clamp(int(attempts), 1, 5) if attempts else base.max_attempts
    flags = _flag_overrides()
    unchanged = (
        key == base.api_key
        and base_url == base.base_url
        and model == base.model
        and not vision_model
        and provider_key == base.llm_provider
        and provider == base.search_provider
        and endpoint == base.search_endpoint
        and not search_key
        and timeout_s == base.timeout_s
        and max_attempts == base.max_attempts
        and not flags
    )
    if unchanged:
        return base
    use_stored = bool(stored) and key == stored and not base.api_key
    llm_mode = "live" if (session_key or use_stored) else base.llm_mode
    return replace(
        base,
        api_key=key,
        base_url=base_url,
        model=model,
        vision_model=vision_model,
        llm_provider=provider_key,
        llm_mode=llm_mode,
        search_provider=provider,
        search_endpoint=endpoint,
        # 检索密钥只认会话里那个独立输入（或 env 的 CREATORFLOW_SEARCH_API_KEY），
        # **绝不**用 `key` 兜底——否则 Tavily 会把对话密钥写进发往第三方的 body。
        search_api_key=search_key or base.search_api_key,
        timeout_s=timeout_s,
        max_attempts=max_attempts,
        **flags,
    )


def current_input_key() -> str:
    """密钥输入框里**当前**的值（可能还没点「应用」）。

    「记住密钥」要在用户刚填完、还没应用时也能用，否则只能提示
    "先点应用再回来"，多一步就多一个放弃的理由。
    """
    return (st.session_state.get(_WIDGET_KEY) or "").strip()


def session_source(base: Settings, effective: Settings, stored: str = "") -> str:
    """密钥来源：环境变量 / 本机保存 / 本次会话 / 无。界面靠它说清"这个 key 是哪来的"。"""
    key = effective.api_key
    if not key:
        return "无"
    if stored and key == stored and key != base.api_key:
        return "本机保存"
    if key != base.api_key:
        return "本次会话"
    return "环境变量"


def mode_caption(base: Settings, effective: Settings, stored: str = "") -> str:
    """那行"模式 + 来源"，让 mock/live 的切换原因一眼可见。"""
    source = session_source(base, effective, stored)
    if effective.effective_mode == "live":
        return f"模式：`live`（密钥来自{source}）"
    if source != "无":
        return f"模式：`{effective.effective_mode}`（已配密钥但模式不是 live）"
    return f"模式：`{effective.effective_mode}`（未配置密钥）"


def _clamp(value: int, low: int, high: int) -> int:
    """会话里来的数字必须夹回合法区间：Settings 的范围校验只在读 env 时跑。"""
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return low


# ---------------------------------------------------------------- 回调

def clear_session() -> None:
    """清掉会话密钥与全部会话覆盖，让输入框回到 env 默认值（否则下次打开又看到旧值）。"""
    st.session_state.pop(SESSION_TIMEOUT, None)
    st.session_state.pop(SESSION_ATTEMPTS, None)
    # 输入框也要回默认：否则点「清除」后输入框还停在旧值，看起来像没清掉
    st.session_state.pop(_WIDGET_TIMEOUT, None)
    st.session_state.pop(_WIDGET_ATTEMPTS, None)
    # 输入框也要回默认：否则点「清除」后输入框还停在旧值，看起来像没清掉
    st.session_state.pop(_WIDGET_TIMEOUT, None)
    st.session_state.pop(_WIDGET_ATTEMPTS, None)
    for key in (
        SESSION_KEY,
        SESSION_BASE_URL,
        SESSION_MODEL,
        SESSION_VISION_MODEL,
        SESSION_PROVIDER,
        SESSION_SEARCH_PROVIDER,
        SESSION_SEARCH_ENDPOINT,
        SESSION_SEARCH_KEY,
        SESSION_PROBE,
        SESSION_MODEL_OPTIONS,
        SESSION_MODEL_NOTE,
        SESSION_LOCAL_PROBE,
        *_FLAG_FIELDS,
    ):
        st.session_state.pop(key, None)
    for key in (
        _WIDGET_KEY,
        _WIDGET_BASE,
        _WIDGET_PROVIDER,
        _WIDGET_MODEL_PICK,
        _WIDGET_MODEL,
        _WIDGET_VISION_PICK,
        _WIDGET_SEARCH_PROVIDER,
        _WIDGET_SEARCH_ENDPOINT,
        _WIDGET_SEARCH_KEY,
    ):
        st.session_state.pop(key, None)


def apply_local_preset() -> None:
    """一键切到本机 Ollama（填地址、填模型、打开三个本地开关）。

    必须是**回调**：这里改的都是 widget 的 key，而在脚本正文里改已经实例化过的
    widget 会抛 StreamlitAPIException；回调在下一轮渲染之前跑，正好安全。
    """
    st.session_state[SESSION_KEY] = LOCAL_KEY
    st.session_state[SESSION_BASE_URL] = LOCAL_BASE_URL
    st.session_state[SESSION_MODEL] = LOCAL_MODEL
    # 显式点名 ollama：本机 11434 上跑的也可能是别的引擎，只有用户点了
    # 「切到本机」才启用 Ollama 那套能力（json_schema 约束解码等）。
    st.session_state[SESSION_PROVIDER] = "ollama"
    st.session_state[_WIDGET_PROVIDER] = _PROVIDER_LABELS.get("ollama", "")
    for session_key in _FLAG_FIELDS:
        st.session_state[session_key] = True
    st.session_state[_WIDGET_KEY] = LOCAL_KEY
    st.session_state[_WIDGET_BASE] = LOCAL_BASE_URL
    st.session_state[_WIDGET_MODEL] = LOCAL_MODEL
    st.session_state[_WIDGET_MODEL_PICK] = LOCAL_MODEL
    st.session_state[SESSION_LOCAL_PROBE] = None
    st.session_state.pop(SESSION_PROBE, None)  # 换了地址，旧的自检结果作废


def detect_local_engine() -> None:
    """问一次本机 11434：装没装、装了哪些模型；拉到的模型名进主模型下拉。"""
    base_url = (
        st.session_state.get(_WIDGET_BASE)
        or st.session_state.get(SESSION_BASE_URL)
        or LOCAL_BASE_URL
    )
    result: LocalEngineProbe = probe_local_engine(base_url)
    st.session_state[SESSION_LOCAL_PROBE] = result
    if result.models:
        known = list(st.session_state.get(SESSION_MODEL_OPTIONS) or ())
        for name in result.models:
            if name not in known:
                known.append(name)
        st.session_state[SESSION_MODEL_OPTIONS] = known


def _apply() -> None:
    key = (st.session_state.get(_WIDGET_KEY) or "").strip()
    base_url = (st.session_state.get(_WIDGET_BASE) or "").strip()
    provider_label = st.session_state.get(_WIDGET_PROVIDER) or _PROVIDER_LABELS.get("auto", "")
    pick = st.session_state.get(_WIDGET_MODEL_PICK) or ""
    model = (
        st.session_state.get(_WIDGET_MODEL) if pick == CUSTOM_OPTION else pick
    ) or ""
    vision = st.session_state.get(_WIDGET_VISION_PICK) or ""
    provider_label = st.session_state.get(_WIDGET_SEARCH_PROVIDER) or SEARCH_LABELS["none"]
    endpoint = (st.session_state.get(_WIDGET_SEARCH_ENDPOINT) or "").strip()
    search_key = (st.session_state.get(_WIDGET_SEARCH_KEY) or "").strip()

    if key:
        st.session_state[SESSION_KEY] = key
    else:
        st.session_state.pop(SESSION_KEY, None)
    st.session_state[SESSION_BASE_URL] = base_url
    st.session_state[SESSION_MODEL] = model.strip()
    st.session_state[SESSION_PROVIDER] = _PROVIDER_BY_LABEL.get(provider_label, "auto")
    st.session_state[SESSION_VISION_MODEL] = "" if vision == FOLLOW_MODEL else vision.strip()
    st.session_state[SESSION_SEARCH_PROVIDER] = _SEARCH_BY_LABEL.get(provider_label, "none")
    st.session_state[SESSION_SEARCH_ENDPOINT] = endpoint
    if search_key:
        st.session_state[SESSION_SEARCH_KEY] = search_key
    else:
        st.session_state.pop(SESSION_SEARCH_KEY, None)
    timeout = st.session_state.get(_WIDGET_TIMEOUT)
    attempts = st.session_state.get(_WIDGET_ATTEMPTS)
    if timeout is not None:
        st.session_state[SESSION_TIMEOUT] = int(timeout)
    if attempts is not None:
        st.session_state[SESSION_ATTEMPTS] = int(attempts)
    st.session_state.pop(SESSION_PROBE, None)  # 换了参数，旧的自检结果作废


def _candidate_settings(base: Settings, stored: str = "") -> Settings:
    """把"面板里现在写着的东西"合成 Settings —— 供『测试连接 / 刷新模型』用，
    这样不必先点『应用』才能测。

    注意：有 key 时必须把 `llm_mode` 一并切成 live。否则 env 默认是 mock 时，
    `effective_mode` 会因为"模式不是 live"而回落到 mock，用户就会看到
    "明明填了 key 却说没填"——这正是用户反馈里第 3 条的复现路径之一。
    """
    # 有会话值时回退到它：widget 在某一轮没被渲染时 Streamlit 会清掉它的 state，
    # 不兜底就会"刚点过应用，再点测试连接又说没填密钥"。
    key = (
        st.session_state.get(_WIDGET_KEY)
        or st.session_state.get(SESSION_KEY)
        or stored
        or ""
    ).strip()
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
    provider_label = st.session_state.get(_WIDGET_PROVIDER)
    provider_key = (
        _PROVIDER_BY_LABEL.get(provider_label, base.llm_provider)
        if provider_label
        else st.session_state.get(SESSION_PROVIDER, base.llm_provider)
    )
    endpoint = (
        st.session_state.get(_WIDGET_SEARCH_ENDPOINT)
        or st.session_state.get(SESSION_SEARCH_ENDPOINT)
        or base.search_endpoint
    ).strip()
    # 与 `effective_settings` 同一口径：widget → 会话 → env 的独立检索密钥；
    # 对话密钥 `key` 绝不参与（Tavily 会把它写进请求 body）。
    search_key = (
        st.session_state.get(_WIDGET_SEARCH_KEY)
        or st.session_state.get(SESSION_SEARCH_KEY)
        or base.search_api_key
        or ""
    ).strip()
    timeout = st.session_state.get(_WIDGET_TIMEOUT) or st.session_state.get(SESSION_TIMEOUT)
    attempts = st.session_state.get(_WIDGET_ATTEMPTS) or st.session_state.get(SESSION_ATTEMPTS)
    return replace(
        base,
        api_key=key,
        base_url=base_url,
        model=str(pick).strip(),
        vision_model="" if vision == FOLLOW_MODEL else str(vision).strip(),
        llm_provider=provider_key,
        llm_mode="live" if key and key != base.api_key else base.llm_mode,
        search_provider=provider,
        search_endpoint=endpoint,
        search_api_key=search_key,
        timeout_s=_clamp(int(timeout), 1, 600) if timeout else base.timeout_s,
        max_attempts=_clamp(int(attempts), 1, 5) if attempts else base.max_attempts,
        **_flag_overrides(),
    )


# ---------------------------------------------------------------- 面板

def _model_options(base: Settings, current: str) -> list[str]:
    """下拉选项 = 拉到的真实清单 + 当前服务商的候选 + 预设 + 当前值（去重保序）。"""
    provider_key = st.session_state.get(SESSION_PROVIDER) or base.llm_provider
    profile = get_provider(provider_key)
    provider_models = profile.chat_models if profile is not None else ()
    options: list[str] = []
    for item in st.session_state.get(SESSION_MODEL_OPTIONS) or ():
        if item and item not in options:
            options.append(item)
    for item in (*provider_models, *PRESET_MODELS, current, base.model):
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


def _show_local(result: LocalEngineProbe) -> None:
    """本机引擎的探测结果：跑起来且有模型才算成功；"跑起来但没模型"也只给提示。"""
    if result.running and result.models:
        st.success(result.message_zh)
    else:
        st.warning(result.message_zh)


def _pick_model() -> None:
    """主模型下拉：选完立刻写进会话（选了「自定义…」就先不动，等文本框里填）。"""
    pick = st.session_state.get(_WIDGET_MODEL_PICK) or ""
    if pick and pick != CUSTOM_OPTION:
        st.session_state[SESSION_MODEL] = pick


def _pick_provider_profile() -> None:
    """服务商下拉：选完就把地址与模型候选填好，省掉去查文档。

    只覆盖"能确定的东西"：`auto` / `custom` 不动地址（那是用户自己写的），
    服务商没给视觉模型时把视觉位退回「跟随主模型」——而不是留一个别的服务商
    的视觉模型名，让它去 404。
    """
    label = st.session_state.get(_WIDGET_PROVIDER) or ""
    key = _PROVIDER_BY_LABEL.get(label, "auto")
    profile = get_provider(key)
    st.session_state[SESSION_PROVIDER] = key
    st.session_state.pop(SESSION_PROBE, None)  # 换了服务商，旧的自检结果作废
    st.session_state.pop(SESSION_MODEL_OPTIONS, None)

    if profile is None or not profile.base_url:
        return

    st.session_state[SESSION_BASE_URL] = profile.base_url
    st.session_state[_WIDGET_BASE] = profile.base_url
    if profile.chat_models:
        st.session_state[SESSION_MODEL] = profile.chat_models[0]
        st.session_state[_WIDGET_MODEL] = profile.chat_models[0]
        st.session_state[_WIDGET_MODEL_PICK] = profile.chat_models[0]
    if profile.vision_models:
        st.session_state[SESSION_VISION_MODEL] = profile.vision_models[0]
        st.session_state[_WIDGET_VISION_PICK] = profile.vision_models[0]
    else:
        st.session_state[SESSION_VISION_MODEL] = ""
        st.session_state[_WIDGET_VISION_PICK] = FOLLOW_MODEL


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


def _status_line(base: Settings, stored: str = "") -> str:
    """一句话说清"现在到底用的是什么"，省得人在面板与页面之间来回猜。"""
    live = effective_settings(base, stored)
    if not live.api_key:
        mode = "mock（未配置密钥）"
    elif stored and live.api_key == stored and live.api_key != base.api_key:
        mode = "live（密钥来自本机保存）"
    elif base.api_key and live.api_key == base.api_key:
        mode = "live（密钥来自 .env）"
    else:
        mode = "live（密钥来自本次会话）"
    where = " · 本机模型" if _is_local_url(live.base_url) else ""
    profile = get_provider(live.llm_provider)
    provider_note = (
        f" · 服务商 {profile.label}"
        if profile is not None and profile.key not in ("auto", "custom")
        else ""
    )
    flags = " · ".join(
        name
        for name, on in (
            ("关思考", live.no_think),
            ("schema", live.json_schema),
        )
        if on
    )
    tail = f" · 本地开关 {flags}" if flags else ""
    return f"当前生效 · 模式 {mode} · 用 `{live.model}`{provider_note}{where}{tail}"


_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


def _is_local_url(base_url: str) -> bool:
    """只有 host 精确命中本机地址才算"本机模型"。

    以前用子串匹配（`"localhost" in url`），`https://evil.com/localhost`
    会被误判成本机；这里改成 `urlsplit` 解析后比对 hostname（`[::1]` 会被
    自动还原成 `::1`）。`api.deepseek.com` 走代理也可能叫 127.0.0.1，
    所以"本机"只影响界面文案与开关提示，不参与信任判断。
    """
    raw = (base_url or "").strip()
    if not raw:
        return False
    # 允许省略协议（例如 `127.0.0.1:11434`）：补 `//` 让 urlsplit 按 netloc 解析。
    # 畸形地址（例如 `https://[::1].evil.com`）urlsplit 会抛 ValueError：当作非本机。
    try:
        parsed = urlsplit(raw if "://" in raw else f"//{raw}")
    except ValueError:
        return False
    return (parsed.hostname or "").lower() in _LOCAL_HOSTS


def render_panel(base: Settings, effective: Settings, stored: str = "") -> None:
    """渲染模型连接面板。现在挂在设置页 01，宽度够，不再受侧栏 300px 的挤压。"""
    # 先把输入框的初值塞进 session_state，再建 widget：
    # 同时给 `value=` 和 `key=` 会让 Streamlit 报警告（"default value + session state"）。
    effective_model = effective.model
    options = _model_options(base, effective_model)
    st.session_state.setdefault(_WIDGET_KEY, st.session_state.get(SESSION_KEY, ""))
    st.session_state.setdefault(_WIDGET_BASE, base.base_url)
    st.session_state.setdefault(
        _WIDGET_PROVIDER,
        _PROVIDER_LABELS.get(effective.llm_provider) or _PROVIDER_LABELS["auto"],
    )
    st.session_state.setdefault(
        _WIDGET_MODEL_PICK,
        effective_model if effective_model in options else CUSTOM_OPTION,
    )
    st.session_state.setdefault(_WIDGET_MODEL, effective_model)
    st.session_state.setdefault(_WIDGET_TIMEOUT, effective.timeout_s)
    st.session_state.setdefault(_WIDGET_ATTEMPTS, effective.max_attempts)

    st.divider()
    st.markdown(
        '<div style="font-size:11px;letter-spacing:.02em;color:var(--cf-muted);'
        'margin:.85rem 0 .4rem">模型连接 · 本次会话</div>',
        unsafe_allow_html=True,
    )
    st.caption(mode_caption(base, effective, stored))
    st.caption(
        "填入密钥即可在本机试真实模型：默认**只存在内存里**，不写 `.env`、不写数据库、不写日志；"
        "关掉标签页就失效。需要长期生效就在下面勾「在本机记住密钥」。"
    )
    if stored:
        st.caption(f"本机已保存密钥：`{mask_key(stored)}`（输入框留空则继续使用它）")

    # 面板**不放进 expander**：expander 收起时里面的 widget 不在本轮渲染里，
    # Streamlit 会把它们的值清掉——"填了 key、点了应用、再点测试连接又说没填"就是这么来的。
    #
    # 分工（用户实测教出来的一课）：
    # - **下拉框放在表单外**：选完立刻生效，不需要点「应用」。用户选了「DeepSeek 检索」
    #   却没点应用、于是①页一直说"检索未开启"，就是当时把它们也塞进表单的后果。
    # - **文本框放在表单里**：`st.text_input` 的值只在回车/失焦时提交给服务端，
    #   普通按钮点下去拿到的还是上一次的值，必须靠表单提交。
    st.selectbox(
        "服务商",
        [profile.label for profile in provider_choices()],
        key=_WIDGET_PROVIDER,
        on_change=_pick_provider_profile,
        help=(
            "选完自动填好接口地址与常用模型候选。选「自动识别」则按地址域名判断；"
            "「自定义」保留你手填的地址。地址形状（/v1、/api/paas/v4、/api/v3）会按服务商自动纠正。"
        ),
    )
    st.selectbox(
        "主模型（生成用）",
        [*_model_options(base, effective_model), CUSTOM_OPTION],
        key=_WIDGET_MODEL_PICK,
        on_change=_pick_model,
        help="选完立刻生效。清单优先来自服务商 /models，也可以选「自定义…」手填。",
    )
    st.markdown(
        '<div class="cf-flabel">本机模型（Ollama） · 装一次，以后断网也能用</div>',
        unsafe_allow_html=True,
    )
    st.caption("消息不出这台机器。点「切到本机」会填好地址与模型，并打开本地必需的开关。")
    # 侧栏只有 ~300px：两个按钮并排时中文标签会被截成「一键切到…」，
    # 所以标签压到 4 个字（含义放进 help），保持与表单里那两行按钮同样的体量。
    col_local, col_detect = st.columns(2)
    col_local.button(
        "切到本机",
        width="stretch",
        on_click=apply_local_preset,
        help="填入 127.0.0.1:11434/v1 与 qwen3-8b-local，并打开关思考 / schema / 挂来源三个开关；改完点「测试连接」验证。",
    )
    col_detect.button(
        "检测本机",
        width="stretch",
        on_click=detect_local_engine,
        help="问一次本机 11434 端口：装没装、装了哪些模型。只读，不动任何设置。",
    )
    _local = st.session_state.get(SESSION_LOCAL_PROBE)
    if _local is not None:
        _show_local(_local)
    # 只放静态文字（本项目的约定：expander 里不放 widget，否则值会被 Streamlit 清掉）
    with st.expander("本地模型怎么装（三步）", expanded=False):
        st.caption("① 装 Ollama（只需一次）：`winget install Ollama.Ollama`，或双击安装包；装完它常驻 11434 端口。")
        st.caption("② 拿模型：`ollama pull qwen3:8b`（或你机器上已有的任一模型）。")
        st.caption("③ 点「切到本机」→「测试连接」；通了就能在 ① 页直接提取。")
        st.caption(
            "要说清的话：本机 8B 给的是草稿，不是结论——条目仍要人逐条确认，"
            "「只抽原文、默认待审」这条红线和云端完全一样。"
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
            help=(
                "OpenAI 兼容的 base_url，例如 https://api.deepseek.com/v1。"
                "漏写 /v1、粘了 /chat/completions、重复 /v1 都会被自动纠正。"
            ),
        )
        # 常驻但禁用，而不是"选自定义才出现"：widget 在两次 rerun 之间增删，
        # 会让前端做节点替换——浏览器开着整页翻译时这一步最容易炸成 removeChild。
        st.text_input(
            "自定义模型名（选「自定义…」时生效）",
            key=_WIDGET_MODEL,
            placeholder="例如 deepseek-chat",
            disabled=st.session_state.get(_WIDGET_MODEL_PICK) != CUSTOM_OPTION,
        )
        # 超时与重试也进面板：自建大模型 30–60s 很常见，写死 30 会让人
        # 误以为"模型坏了"。改完点「应用」立即生效，不用改 .env 重启。
        st.number_input(
            "超时（秒）",
            min_value=1,
            max_value=600,
            key=_WIDGET_TIMEOUT,
            help="单次模型请求的最长等待。自建大模型常见 30–60 秒，慢就调到 120–180。",
        )
        st.number_input(
            "自动重试上限（次）",
            min_value=1,
            max_value=5,
            key=_WIDGET_ATTEMPTS,
            help="超时 / 限流 / 空响应时的自动重试次数；格式错误另有独立的修复重试。",
        )
        st.caption("上面的输入框改完点「应用」；下拉框是选完就生效，不用点。")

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

    st.caption(_status_line(base, stored))

    if refresh_clicked:
        candidate = _candidate_settings(base, stored)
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
        candidate = _candidate_settings(base, stored)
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
        if _is_local_url(effective.base_url):
            st.caption("本机模型不需要密钥：留着的 `ollama` 只是占位，Ollama 不校验它。")
        else:
            st.caption(f"当前生效密钥：`{mask_key(effective.api_key)}`")
    if effective.effective_mode == "live":
        if _is_local_url(effective.base_url):
            st.caption(
                f"生成用 `{effective.model}`；"
                "本机推理不产生费用，但比云端慢，且 8B 给的是草稿——条目仍要人逐条确认。"
            )
        else:
            st.caption(
                f"生成用 `{effective.model}`；真实调用会计费，失败按超时/限流自动重试。"
            )
    else:
        st.caption("离线演示模式：用规则抽样例，用来看清流程与校验闸门。")


def build_session_llm(settings: Settings):
    """给 `ui/runtime` 用的工厂包装（保持 ui 只依赖 services 的门面）。"""
    return build_llm(settings)
