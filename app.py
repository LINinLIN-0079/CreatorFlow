"""CreatorFlow 唯一入口：页面配置、侧栏路由、启动自检。

这里**不放业务规则**。页面自身在 `ui/*`，业务在 `services/*`，
纯逻辑在 `core/*`。入口只做四件事：
1. 读配置（失败则给中文原因并停止，绝不白屏）；
2. 初始化日志与运行期目录；
3. 读偏好（落盘的设置）并把「完全本机」守卫挂上；
4. 按侧栏选择渲染流程页或设置页。

侧栏只放流程：品牌、①–④ 单选、进度一句话、一个设置入口。
模型连接、出网流水、脱敏、版本号这些都不属于"第几步"，全部搬进 `ui/settings_page.py`。
"""

from __future__ import annotations

import streamlit as st

from config.logging_conf import get_logger, setup_logging
from config.settings import Settings, SettingsError, load_settings
from services import credentials, net_audit, preferences
from ui import connection, runtime, theme
from ui.html_hints import apply_live_motion

# 流程：只有这四步算"流程"，顺序就是数据本身要求的顺序。
FLOW_PAGES: dict[str, str] = {
    "① 导入与提取": "ui.import_page",
    "② 人工审核": "ui.review_page",
    "③ 信息图谱": "ui.graph_page",
    "④ 导出": "ui.export_page",
}

SETTINGS_LABEL = "设置"
SETTINGS_FLAG = "cf_show_settings"
FLOW_KEY = "cf_flow_choice"


def _page_index(raw: str | list[str] | tuple[str, ...]) -> int:
    """深链参数 → 侧栏起始项。

    重复参数（`?page=a&page=b`）在 Streamlit 里会变成 list：直接拿去查 dict
    会 TypeError，页面整页崩掉；取第一个，认不出来就回第一页。
    """
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    name = raw.strip() if isinstance(raw, str) else ""
    return list(FLOW_PAGES).index(name) if name in FLOW_PAGES else 0


def _wants_settings(raw: str | list[str] | tuple[str, ...]) -> bool:
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    name = raw.strip() if isinstance(raw, str) else ""
    return name in {SETTINGS_LABEL, "⑤ 设置", "settings"} or bool(
        st.session_state.get(SETTINGS_FLAG)
    )


def _bootstrap() -> Settings:
    """读取配置并初始化。缺 key 不是错误；取值非法才停止并说明原因。"""
    try:
        settings = load_settings()
    except SettingsError as exc:
        st.error(f"**启动失败：配置不可用**\n\n{exc}")
        st.caption("提示：没有配置密钥不影响启动，默认会进入离线演示模式。")
        st.stop()
        raise  # 让类型检查器知道此处不会继续

    settings.ensure_dirs()
    setup_logging(settings)
    get_logger().info(
        "app start mode=%s provider=%s model=%s python=%s db=%s",
        settings.effective_mode,
        settings.llm_provider,
        settings.model,
        settings.python_version,
        settings.db_path,
    )
    return settings


def _remember_flow() -> None:
    """把侧栏选择记进会话：从设置页返回时还停在原来那一步，而不是弹回第一页。"""
    picked = st.session_state.get("cf_flow_radio") or st.session_state.get("cf_flow_radio_settings")
    if picked in FLOW_PAGES:
        st.session_state[FLOW_KEY] = list(FLOW_PAGES).index(picked)


def _leave_settings() -> None:
    """在设置页里点了某个流程页：直接回到流程，不用再点「返回」。"""
    _remember_flow()
    st.session_state[SETTINGS_FLAG] = False


def _sidebar(step: runtime.Journey, in_settings: bool) -> str:
    # 支持 ?page=② 人工审核 这种深链：验收截图、直接指某一页时省一次点击。
    start = int(st.session_state.get(FLOW_KEY, _page_index(st.query_params.get("page", ""))))
    with st.sidebar:
        # 品牌用 div 而不是 st.title：页面标题已经是 h1，侧栏再出一个 h1 会让
        # 每页都有两个一级标题，屏幕阅读器读起来像两篇文档。
        st.markdown('<div class="cf-brand">CreatorFlow</div>', unsafe_allow_html=True)
        st.caption("消息 → 图谱 · 本地运行")
        st.markdown(
            f'<div class="cf-eyebrow" style="margin:.9rem 0 .3rem"><i></i>流程 · '
            f"{len(FLOW_PAGES):02d}</div>",
            unsafe_allow_html=True,
        )
        if in_settings:
            # 在设置页时，流程项仍可点：选了就直接回到那一步。
            choice = st.radio(
                "页面",
                list(FLOW_PAGES),
                index=min(start, len(FLOW_PAGES) - 1),
                label_visibility="collapsed",
                key="cf_flow_radio_settings",
                on_change=_leave_settings,
            )
        else:
            choice = st.radio(
                "页面",
                list(FLOW_PAGES),
                index=min(start, len(FLOW_PAGES) - 1),
                label_visibility="collapsed",
                key="cf_flow_radio",
                on_change=_remember_flow,
            )
        st.markdown(
            f'<div class="cf-journey"><span class="k">进度 {step.done}/{runtime.FLOW_TOTAL}</span>'
            f'<span class="t">{step.next_label}</span></div>',
            unsafe_allow_html=True,
        )
        st.divider()
        label = "← 返回流程" if in_settings else "⚙  设置"
        if st.button(label, use_container_width=True, key="cf_settings_toggle"):
            st.session_state[SETTINGS_FLAG] = not in_settings
            st.rerun()
    return choice


def main() -> None:
    st.set_page_config(
        page_title="CreatorFlow · 消息信息图谱",
        page_icon="🕸",
        layout="wide",
        initial_sidebar_state="auto",
    )
    # 全局皮肤（纸、墨、发丝线、动效）必须在任何页面渲染之前注入
    theme.apply_theme()
    base = _bootstrap()
    data_dir = base.db_path.parent
    prefs = preferences.load(data_dir)
    # 本机保存的密钥（默认没有）：只在没有会话/环境变量密钥时补上。
    stored = credentials.load(data_dir)
    settings = connection.effective_settings(base, stored.api_key if stored else "")
    if settings.effective_mode != base.effective_mode or settings.api_key != base.api_key:
        get_logger().info(
            "app effective mode=%s key_source=%s",
            settings.effective_mode,
            "stored" if stored and settings.api_key == stored.api_key else "session/env",
        )
    # 侧栏「完全本机」不是装饰：它把守卫打开，非本机地址的请求会在出口处
    # 被拦下（services.net_audit.check 挂在 llm_client 上）。值来自设置页，落盘生效。
    net_audit.set_guard(prefs.local_only)
    # 进度取自库里现有的事实（有没有消息/提取/审核/图谱/导出），只读，不改状态。
    step = runtime.journey(runtime.get_repo(settings))
    in_settings = _wants_settings(st.query_params.get("page", ""))
    choice = _sidebar(step, in_settings)
    # 同源注入（每次 rerun 一次）：把父页面标成中文、禁掉整页翻译。
    apply_live_motion(st.session_state.pop("cf_mood", "idle"))

    if in_settings:
        from ui import settings_page

        settings_page.render(settings, base)
        return

    st.session_state[SETTINGS_FLAG] = False
    module = __import__(FLOW_PAGES[choice], fromlist=["render"])
    module.render(settings)


main()
