"""CreatorFlow 唯一入口：页面配置、侧栏路由、启动自检。

这里**不放业务规则**。页面自身在 `ui/*`，业务在 `services/*`，
纯逻辑在 `core/*`。入口只做三件事：
1. 读配置（失败则给中文原因并停止，绝不白屏）；
2. 初始化日志与运行期目录；
3. 按侧栏选择调用对应页面的 `render(settings)`。
"""

from __future__ import annotations

import streamlit as st

from config.logging_conf import get_logger, setup_logging
from config.settings import Settings, SettingsError, load_settings
from services import net_audit
from ui import components, connection, runtime, security_panel, theme
from ui.html_hints import apply_live_motion

APP_VERSION = "0.1.0"

PAGES: dict[str, str] = {
    "① 项目与资料": "ui.project_page",
    "② 策略工作台": "ui.strategy_page",
    "③ 内容编辑与审核": "ui.editor_page",
    "④ 信息图谱": "ui.graph_page",
    "⑤ 导出与历史": "ui.export_page",
}


def _page_index(raw: str | list[str] | tuple[str, ...]) -> int:
    """深链参数 → 侧栏起始项。

    重复参数（`?page=a&page=b`）在 Streamlit 里会变成 list：直接拿去查 dict
    会 TypeError，页面整页崩掉；取第一个，认不出来就回第一页。
    """
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    name = raw.strip() if isinstance(raw, str) else ""
    return list(PAGES).index(name) if name in PAGES else 0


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
        "app start mode=%s model=%s python=%s db=%s",
        settings.effective_mode,
        settings.model,
        settings.python_version,
        settings.db_path,
    )
    return settings


def _sidebar(settings: Settings, base: Settings, step: runtime.Journey) -> str:
    # 支持 ?page=② 策略工作台 这种深链：验收截图、给评委直接指某一页时省一次点击。
    # 认不出来就回第一页，不报错。
    start = _page_index(st.query_params.get("page", ""))
    with st.sidebar:
        # 品牌用 div 而不是 st.title：页面标题已经是 h1，侧栏再出一个 h1 会让
        # 每页都有两个一级标题，屏幕阅读器读起来像两篇文档。
        st.markdown('<div class="cf-brand">CreatorFlow</div>', unsafe_allow_html=True)
        st.caption("AI 传播工作台 · 本地运行 · 无需联网")
        st.markdown(
            f'<div class="cf-eyebrow" style="margin:.9rem 0 .3rem"><i></i>卷宗索引 · '
            f"{len(PAGES):02d}</div>",
            unsafe_allow_html=True,
        )
        choice = st.radio("页面", list(PAGES), index=start, label_visibility="collapsed")
        # 一行进度：走了几步、下一步做什么。侧栏只放文字，不放控件。
        components.sidebar_journey(step.done, runtime.FLOW_TOTAL, step.next_label)
        st.divider()
        # 下面三行是「当前这一卷是谁签的」：模式、模型、版本，测试也按它们断言
        st.caption(connection.mode_caption(base, settings))
        st.caption(f"模型：`{settings.model}`")
        st.caption(f"版本：v{APP_VERSION}")
        if settings.effective_mode == "mock":
            st.caption("离线演示模式：配好 `.env` 里的密钥即可切换真实模型。")
        # 保密优先：出网流水要第一眼看到，不该压在一长串模型参数底下。
        security_panel.render_panel()
        connection.render_panel(base, settings)
    return choice


def main() -> None:
    st.set_page_config(
        page_title="CreatorFlow · AI 传播工作台",
        page_icon="🧭",
        layout="wide",
        initial_sidebar_state="auto",
    )
    # 全局皮肤（纸、墨、发丝线、动效）必须在任何页面渲染之前注入
    theme.apply_theme()
    base = _bootstrap()
    settings = connection.effective_settings(base)
    # 侧栏那个「完全本机」开关不是装饰：它把守卫打开，非本机地址的请求会在出口处
    # 被拦下（services.net_audit.check 挂在 llm_client / search_service 上）。
    net_audit.set_guard(security_panel.local_only())
    # 进度取自库里现有的事实（有没有资料/策略/内容/导出），只读，不改状态。
    step = runtime.journey(runtime.get_repo(settings))
    choice = _sidebar(settings, base, step)
    # 同源注入（每次 rerun 一次）：把父页面标成中文、禁掉整页翻译，并把「方块小鱼」
    # 挂到页面右下那片水里。Streamlit 的 index.html 是 lang="en"，浏览器会建议"翻译
    # 英文页面"，一旦翻译，DOM 被替换后重渲染会抛 removeChild（用户实测过）。
    # 心情由页面写入 session_state，这里取一次就清掉——只当表情信号，不参与业务判断。
    apply_live_motion(st.session_state.pop("cf_mood", "idle"))
    module = __import__(PAGES[choice], fromlist=["render"])
    module.render(settings)


main()
