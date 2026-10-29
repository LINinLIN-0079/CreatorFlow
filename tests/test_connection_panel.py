"""「模型连接」面板的行为测试（AppTest 真点）。

要证明的是**边界**，不是"按钮能点"：
- 不填密钥时应用照旧进 mock（这条不能被面板破坏）；
- 填了密钥并『应用』后，全应用切到 live，且界面只显示遮码；
- 『清除』能干净退回 mock；
- key 不写进环境变量、不写 `.env`；
- 换一个 key 必须重建客户端（缓存键里放指纹，不放 key 本身）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app.py"
API_KEY = "sk-live-0123456789abcdef"


def _fresh_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppTest:
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    return app


def _sidebar_text(app: AppTest) -> str:
    parts = [c.value for c in app.sidebar.caption]
    parts += [m.value for m in app.sidebar.markdown]
    return " ".join(parts)


def _button(app: AppTest, label: str):
    matches = [b for b in app.sidebar.button if b.label == label]
    assert matches, f"侧栏找不到按钮：{label}"
    return matches[0]


def _key_input(app: AppTest):
    matches = [t for t in app.sidebar.text_input if t.label == "API Key"]
    assert matches, "侧栏找不到 API Key 输入框"
    return matches[0]


def test_面板默认收起且说明只存内存(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    assert not app.exception, [e.value for e in app.exception]
    text = _sidebar_text(app)
    assert "未配置密钥" in text
    assert "只存在内存里" in text
    assert "不写" in text  # 「不写 .env、不写数据库、不写日志」


def test_不填密钥时应用不会把模式改成live(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    _button(app, "应用").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert "mock" in _sidebar_text(app)


def test_填了密钥并应用后全应用切到live且只显示遮码(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    _key_input(app).set_value(API_KEY)
    _button(app, "应用").click().run()

    assert not app.exception, [e.value for e in app.exception]
    text = _sidebar_text(app)
    assert "live" in text
    assert "本次会话" in text
    assert "sk-…cdef" in text, f"应显示遮码，实际：{text!r}"
    assert API_KEY not in text, "界面不得回显完整密钥"
    # 密钥不进环境变量
    assert os.environ.get("CREATORFLOW_API_KEY") is None


def test_清除后退回mock且输入框清空(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)
    _key_input(app).set_value(API_KEY)
    _button(app, "应用").click().run()

    _button(app, "清除").click().run()

    assert not app.exception, [e.value for e in app.exception]
    text = _sidebar_text(app)
    assert "mock" in text
    assert API_KEY not in text
    assert _key_input(app).value == ""


def test_面板不写env文件(monkeypatch, tmp_path) -> None:
    env_file = ROOT / ".env"
    before = env_file.read_bytes() if env_file.exists() else None

    app = _fresh_app(monkeypatch, tmp_path)
    _key_input(app).set_value(API_KEY)
    _button(app, "应用").click().run()

    after = env_file.read_bytes() if env_file.exists() else None
    assert after == before, "连接面板绝不能改 .env"


def test_没填密钥点测试连接时给离线提示(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    _button(app, "测试连接").click().run()

    assert not app.exception, [e.value for e in app.exception]
    warnings = " ".join(w.value for w in app.warning)
    assert "离线演示" in warnings


def test_缓存键里放的是指纹而不是密钥() -> None:
    from ui.runtime import key_fingerprint

    fp = key_fingerprint(API_KEY)

    assert len(fp) == 12
    assert API_KEY not in fp
    assert key_fingerprint(API_KEY) == fp
    assert key_fingerprint(API_KEY + "x") != fp
    assert key_fingerprint("") == ""


def test_填了密钥直接点测试连接时密钥真的提交到了后端(monkeypatch, tmp_path):
    """用户反馈的原 bug：填了 key 点「测试连接」，界面却说「还没填密钥」。

    根因是 `st.text_input` 的值只在回车/失焦时提交，普通按钮点下去时服务端
    拿到的还是上一次的值。改成表单提交后，这条用例盯的就是「后端收到了 key」。
    """
    from services.llm_probe import ProbeResult

    seen: dict[str, str] = {}

    def fake_probe(settings, **_kwargs):
        seen["api_key"] = settings.api_key
        return ProbeResult(ok=True, mode="live", message_zh="连接成功：这是测试替身")

    monkeypatch.setattr("ui.connection.probe_connection", fake_probe)

    app = _fresh_app(monkeypatch, tmp_path)
    _key_input(app).set_value(API_KEY)
    _button(app, "测试连接").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert seen.get("api_key") == API_KEY, "测试连接必须拿到刚填的密钥"
    success = " ".join(s.value for s in app.success)
    assert "连接成功" in success, success


def test_应用与测试连接都在表单里提交(monkeypatch, tmp_path):
    """两个动作都必须是 form_submit_button —— 否则又回到「点按钮拿到旧值」的老 bug。"""
    app = _fresh_app(monkeypatch, tmp_path)

    labels = [b.label for b in app.sidebar.button]
    assert "应用" in labels and "测试连接" in labels
    # 普通 st.button 的 proto 是 baseButton；form 提交按钮也是 button，但不在 st.form 外可用，
    # 这里用行为断言：填值后直接点（不按回车）也能生效。
    _key_input(app).set_value(API_KEY)
    _button(app, "应用").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert "live" in _sidebar_text(app)


def test_应用之后输入框被清空也能用会话密钥测试连接(monkeypatch, tmp_path):
    """回归：面板收起会让 Streamlit 清掉输入框的 widget state。

    清掉之后如果 `_candidate_settings` 只读 widget，就会退回"没填密钥"——
    这正是用户看到的现象。这里模拟 widget 被清空，要求仍用会话里的密钥。
    """
    from services.llm_probe import ProbeResult

    seen: dict[str, str] = {}
    monkeypatch.setattr(
        "ui.connection.probe_connection",
        lambda settings, **_kw: (
            seen.setdefault("api_key", settings.api_key),
            ProbeResult(ok=True, mode="live", message_zh="连接成功：替身"),
        )[1],
    )

    app = _fresh_app(monkeypatch, tmp_path)
    _key_input(app).set_value(API_KEY)
    _button(app, "应用").click().run()

    # 模拟 widget state 被清空（用户收起面板 / 切页后 Streamlit 回收 widget 都会这样）
    app.session_state["cf_key_input"] = ""
    _button(app, "测试连接").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert seen.get("api_key") == API_KEY, "widget 被清空时应回退到会话密钥"

def test_选了检索服务但没填端点也判定为已开启(monkeypatch, tmp_path) -> None:
    """回归：用户选了「DeepSeek 检索」却没写端点，① 页却说"检索未开启"。

    placeholder 写着"留空用服务的默认地址"，那 `search_enabled` 就必须认这个兜底，
    否则界面上"选了服务"和"能不能用"永远对不上。
    """
    from config.settings import SEARCH_DEFAULT_ENDPOINTS, load_settings

    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setenv("CREATORFLOW_SEARCH_ENDPOINT", "")
    settings = load_settings(dotenv="")

    assert settings.search_enabled is True
    assert settings.search_endpoint_resolved == SEARCH_DEFAULT_ENDPOINTS["deepseek"]


def test_custom检索没端点时仍算未开启(monkeypatch) -> None:
    """custom 没有默认地址，判断不能放宽——否则会去请求一个空 URL。"""
    from config.settings import load_settings

    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "custom")
    monkeypatch.setenv("CREATORFLOW_SEARCH_ENDPOINT", "")
    settings = load_settings(dotenv="")

    assert settings.search_enabled is False
    assert settings.search_endpoint_resolved == ""


def test_选了检索服务立刻生效不需要点应用(monkeypatch, tmp_path) -> None:
    """回归：用户选了「DeepSeek 检索」却没点应用，① 页一直说"检索未开启"。

    修法不是加提示，而是把下拉框搬出表单——选完就写进会话，与人的直觉一致。
    """
    app = _fresh_app(monkeypatch, tmp_path)

    app.sidebar.selectbox(key="cf_search_provider").set_value("DeepSeek 检索").run()

    assert app.session_state["cf_session_search_provider"] == "deepseek"
    assert "检索 已开启" in _sidebar_text(app) + " ".join(c.value for c in app.sidebar.caption)


def test_检索服务切成关闭后端点被清空(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)
    app.sidebar.selectbox(key="cf_search_provider").set_value("DeepSeek 检索").run()
    app.sidebar.selectbox(key="cf_search_provider").set_value("关闭（不联网）").run()

    assert app.session_state["cf_session_search_provider"] == "none"
    assert app.session_state["cf_session_search_endpoint"] == ""



def test_面板输入框数量不随下拉变化(monkeypatch, tmp_path):
    """widget 增删会让前端做节点替换，浏览器开着整页翻译时最容易炸成 removeChild。

    所以「自定义模型名」「检索端点」改成常驻（不可用时灰着），这条用例守住这个约定。
    """
    for provider in ("none", "deepseek"):
        app = _fresh_app(monkeypatch, tmp_path)
        app.sidebar.selectbox[2].set_value(
            {"none": "关闭（不联网）", "deepseek": "DeepSeek 检索"}[provider]
        )
        app.run()
        labels = [x.label for x in app.sidebar.text_input]
        assert sum(1 for x in labels if "自定义模型名" in x) == 1, labels
        assert sum(1 for x in labels if "检索端点" in x) == 1, labels


def test_页面声明成中文且禁止整页翻译():
    """Streamlit 原生 index.html 是 lang="en"，浏览器会因此建议翻译英文页面；
    翻译后 Streamlit 重渲染会抛 removeChild（用户实测）。"""
    from ui import html_hints

    assert "zh-CN" in html_hints._HINT
    assert "notranslate" in html_hints._HINT
    assert callable(html_hints.apply_language_hints)
