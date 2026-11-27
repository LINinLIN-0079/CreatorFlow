"""界面冒烟：四个页面在没有数据时都能打开，不抛异常。

用 Streamlit 的 AppTest 跑真实脚本：它抓的是"页面渲染时到底有没有炸"，
比 import 一下模块强得多（大部分 Streamlit 崩溃发生在渲染路径上）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
PAGES = ["① 导入与提取", "② 人工审核", "③ 信息图谱", "④ 导出"]


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "ui.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CREATORFLOW_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("CREATORFLOW_LLM_MODE", "mock")
    yield
    os.environ.pop("CREATORFLOW_DB_PATH", None)


def _run(page: str) -> AppTest:
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    at.query_params["page"] = page
    at.run()
    return at


@pytest.mark.parametrize("page", PAGES)
def test_pages_render_without_data(app_env, page):
    at = _run(page)
    assert not at.exception, f"{page} 渲染时抛异常：{at.exception}"
    assert at.title, f"{page} 没有渲染标题"


def test_sidebar_lists_all_pages(app_env):
    at = _run(PAGES[0])
    assert not at.exception
    labels = [radio.options for radio in at.radio]
    assert any(PAGES[0] in (options or []) for options in labels)


SETTINGS_PAGE = "设置"


def test_sidebar_only_has_flow_items(app_env):
    """侧栏只有流程四项：模型/密钥/出网/版本都搬进设置页了。"""
    at = _run(PAGES[0])
    assert not at.exception
    flow_radios = [radio for radio in at.radio if len(radio.options) == len(PAGES)]
    assert flow_radios, "侧栏应该是一个四步流程的单选"
    assert set(flow_radios[0].options) == set(PAGES)
    assert any("设置" in str(button.label) for button in at.button)


def test_settings_page_renders(app_env):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception, f"设置页渲染失败：{at.exception}"
    assert at.title and "设置" in at.title[0].value
    # 默认落在「01 模型连接」：右侧的「当前生效」卡片是这一段的标志
    text = " ".join(str(item.value) for item in at.markdown)
    assert "当前生效" in text
    assert any("应用" in str(button.label) for button in at.button)


SETTINGS_PAGE = "设置"


def test_sidebar_only_has_flow_items(app_env):
    """侧栏只有流程四项：模型/密钥/出网/版本都搬进设置页了。"""
    at = _run(PAGES[0])
    assert not at.exception
    flow_radios = [radio for radio in at.radio if len(radio.options) == len(PAGES)]
    assert flow_radios, "侧栏应该是一个四步流程的单选"
    assert set(flow_radios[0].options) == set(PAGES)
    assert any("设置" in str(button.label) for button in at.button)


def test_settings_page_renders(app_env):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception, f"设置页渲染失败：{at.exception}"
    assert at.title and "设置" in at.title[0].value
    # 默认落在「01 模型连接」：右侧的「当前生效」卡片是这一段的标志
    text = " ".join(str(item.value) for item in at.markdown)
    assert "当前生效" in text
    assert any("应用" in str(button.label) for button in at.button)


def test_settings_page_has_key_persistence_block(app_env):
    """01 模型连接下面必须有「密钥持久化」：默认关闭、说明是明文。"""
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    text = " ".join(str(item.value) for item in at.markdown)
    assert "密钥持久化" in text
    assert "明文" in text
    labels = [str(toggle.label) for toggle in at.toggle]
    assert any("记住 API Key" in label for label in labels)
    # 默认没有保存过 → 开关是关的
    persist = next(toggle for toggle in at.toggle if "记住 API Key" in str(toggle.label))
    assert persist.value is False


def test_settings_page_has_key_persistence_block(app_env):
    """01 模型连接下面必须有「密钥持久化」：默认关闭、说明是明文。"""
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    text = " ".join(str(item.value) for item in at.markdown)
    assert "密钥持久化" in text
    assert "明文" in text
    labels = [str(toggle.label) for toggle in at.toggle]
    assert any("记住 API Key" in label for label in labels)
    # 默认没有保存过 → 开关是关的
    persist = next(toggle for toggle in at.toggle if "记住 API Key" in str(toggle.label))
    assert persist.value is False


def test_saved_key_is_used_on_next_start(app_env, tmp_path):
    """本机保存的密钥：重开页面就能用，且自动切到 live。"""
    from services import credentials

    credentials.save(tmp_path, "sk-demo-1234567890abcdef")
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    text = " ".join(
        str(item.value) for item in [*at.markdown, *at.caption]
    )
    assert "本机已保存密钥" in text
    # 面板那句"模式：live（密钥来自本机保存）"是这条链路是否真正生效的判据
    assert "模式：`live`（密钥来自本机保存）" in text


def test_saved_key_is_used_on_next_start(app_env, tmp_path):
    """本机保存的密钥：重开页面就能用，且自动切到 live。"""
    from services import credentials

    credentials.save(tmp_path, "sk-demo-1234567890abcdef")
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    text = " ".join(
        str(item.value) for item in [*at.markdown, *at.caption]
    )
    assert "本机已保存密钥" in text
    # 面板那句"模式：live（密钥来自本机保存）"是这条链路是否真正生效的判据
    assert "模式：`live`（密钥来自本机保存）" in text


def test_settings_expose_timeout_control(app_env):
    """超时/重试是设置页里的可改项：默认值来自 .env（默认 60s）。"""
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    nums = [num for num in at.number_input if "超时" in str(num.label)]
    assert nums, "设置页应该有「超时（秒）」输入框"
    assert nums[0].value == 60
    assert any("重试" in str(num.label) for num in at.number_input)


def test_settings_expose_timeout_control(app_env):
    """超时/重试是设置页里的可改项：默认值来自 .env（默认 60s）。"""
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception
    nums = [num for num in at.number_input if "超时" in str(num.label)]
    assert nums, "设置页应该有「超时（秒）」输入框"
    assert nums[0].value == 60
    assert any("重试" in str(num.label) for num in at.number_input)


def test_timeout_override_applies_via_session(app_env):
    """设置页把超时改成 120 → 应用 → 会话里记住，后续请求用 120s。"""
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=40)
    at.query_params["page"] = SETTINGS_PAGE
    at.run()
    assert not at.exception

    target = next(num for num in at.number_input if "超时" in str(num.label))
    target.set_value(120)
    apply_button = next(button for button in at.button if str(button.label) == "应用")
    apply_button.click()
    at.run()
    assert not at.exception
    assert at.session_state["cf_session_timeout"] == 120

    # 第二次运行：「当前生效」事实卡里应显示 120s（effective_settings 真的吃到了）
    at.run()
    markdown = " ".join(str(item.value) for item in at.markdown)
    assert "120s / 3 次" in markdown
