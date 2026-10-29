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
from ui import connection
from ui.html_hints import apply_language_hints

APP_VERSION = "0.1.0"

PAGES: dict[str, str] = {
    "① 项目与资料": "ui.project_page",
    "② 策略工作台": "ui.strategy_page",
    "③ 内容编辑与审核": "ui.editor_page",
    "④ 导出与历史": "ui.export_page",
}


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


def _sidebar(settings: Settings, base: Settings) -> str:
    with st.sidebar:
        st.title("🧭 CreatorFlow")
        st.caption("AI 传播工作台 · 本地运行 · 无需联网")
        choice = st.radio("页面", list(PAGES), label_visibility="collapsed")
        st.divider()
        st.caption(connection.mode_caption(base, settings))
        st.caption(f"模型：`{settings.model}`")
        st.caption(f"版本：v{APP_VERSION}")
        if settings.effective_mode == "mock":
            st.caption("🧪 离线演示模式：配好 `.env` 里的密钥即可切换真实模型。")
        connection.render_panel(base, settings)
    return choice


def main() -> None:
    st.set_page_config(
        page_title="CreatorFlow · AI 传播工作台",
        page_icon="🧭",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    # Streamlit 自带 index.html 是 lang="en"，浏览器会因此建议"翻译英文页面"，
    # 一旦翻译，DOM 被替换后 Streamlit 重渲染会抛 removeChild（用户实测过）。
    # 这里尽力把父页面标成中文并禁止整页翻译（同源 iframe 内联脚本）。
    apply_language_hints()
    base = _bootstrap()
    settings = connection.effective_settings(base)
    choice = _sidebar(settings, base)
    module = __import__(PAGES[choice], fromlist=["render"])
    module.render(settings)


main()
