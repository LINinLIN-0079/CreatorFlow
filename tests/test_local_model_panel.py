"""「模型连接」面板里的本地模型入口（切到本机 / 检测本机）。

要证明的边界：
1. 切到本机 = 地址/密钥/模型 + 三个本地开关，且**不需要改 `.env`**；
2. 检测本机只读：跑起来有模型给成功、没启动给能照做的中文提示；
3. 检测到的模型会进主模型下拉；
4. 换开关必须重建客户端（缓存键里要有开关指纹）；
5. 探测引擎本身不依赖 Ollama：`probe_local_engine` 用注入的 transport 就能测。
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app.py"


def _fresh_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppTest:
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    return app


def _button(app: AppTest, label: str):
    matches = [b for b in app.sidebar.button if b.label == label]
    assert matches, f"侧栏找不到按钮：{label}（现有：{[b.label for b in app.sidebar.button]}）"
    return matches[0]


def _sidebar_text(app: AppTest) -> str:
    parts = [c.value for c in app.sidebar.caption]
    parts += [m.value for m in app.sidebar.markdown]
    return " ".join(parts)


def _state(app: AppTest, key: str, default: object = None) -> object:
    """读会话状态；没有这个键就返回 default（AppTest 的 state 不支持 .get）。"""
    try:
        return app.session_state[key]
    except (KeyError, AttributeError):
        return default


# ---------------------------------------------------------------- 探测函数

def test_引擎根地址会去掉v1后缀() -> None:
    from services.llm_probe import engine_root

    assert engine_root("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434"
    assert engine_root("http://127.0.0.1:11434/v1/") == "http://127.0.0.1:11434"
    assert engine_root("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert engine_root("") == ""


def test_探测引擎能读出本机模型清单() -> None:
    from services.llm_probe import probe_local_engine

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/api/tags")  # 探的是引擎接口，不是 /v1/models
        return httpx.Response(200, json={"models": [{"name": "qwen3-8b-local:latest"}, {"name": "qwen3:4b"}]})

    result = probe_local_engine("http://127.0.0.1:11434/v1", transport=httpx.MockTransport(handler))

    assert result.running is True
    assert result.engine_root == "http://127.0.0.1:11434"
    assert result.models == ("qwen3-8b-local:latest", "qwen3:4b")
    assert "本机引擎在跑" in result.message_zh


def test_引擎没启动时给的提示能照做() -> None:
    from services.llm_probe import probe_local_engine

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = probe_local_engine(transport=httpx.MockTransport(handler))

    assert result.running is False
    assert "start_local.bat" in result.message_zh or "Ollama" in result.message_zh
    assert result.error_class == "TIMEOUT"


def test_引擎跑着但一个模型都没有() -> None:
    from services.llm_probe import probe_local_engine

    result = probe_local_engine(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"models": []})))

    assert result.running is True
    assert result.models == ()
    assert "ollama pull" in result.message_zh, result.message_zh


def test_端口上跑的不是引擎() -> None:
    from services.llm_probe import probe_local_engine

    result = probe_local_engine(transport=httpx.MockTransport(lambda r: httpx.Response(404)))

    assert result.running is False
    assert "HTTP 404" in result.message_zh


# ---------------------------------------------------------------- 面板

def test_切到本机写好地址模型并打开三个开关(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    _button(app, "切到本机").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert app.session_state["cf_session_base_url"] == "http://127.0.0.1:11434/v1"
    assert app.session_state["cf_session_model"] == "qwen3-8b-local"
    assert app.session_state["cf_session_api_key"] == "ollama"
    for key in ("cf_session_no_think", "cf_session_json_schema", "cf_session_attach_sources"):
        assert app.session_state[key] is True, key
    # 会话密钥同样不该落到环境变量或 .env
    assert os.environ.get("CREATORFLOW_API_KEY") is None
    text = _sidebar_text(app)
    assert "本机模型" in text
    assert "live" in text


def test_切到本机之后测试连接拿着本机地址(monkeypatch, tmp_path) -> None:
    from services.llm_probe import ProbeResult

    seen: dict[str, str] = {}

    def fake_probe(settings, **_kwargs):
        seen["base_url"] = settings.base_url
        seen["model"] = settings.model
        seen["no_think"] = str(settings.no_think)
        return ProbeResult(ok=True, mode="live", message_zh="连接成功：这是测试替身")

    monkeypatch.setattr("ui.connection.probe_connection", fake_probe)

    app = _fresh_app(monkeypatch, tmp_path)
    _button(app, "切到本机").click().run()
    _button(app, "测试连接").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert seen.get("base_url") == "http://127.0.0.1:11434/v1"
    assert seen.get("model") == "qwen3-8b-local"
    assert seen.get("no_think") == "True", "本机开关必须带到探测请求里"


def test_检测本机成功时提示并列出模型(monkeypatch, tmp_path) -> None:
    from services.llm_probe import LocalEngineProbe

    monkeypatch.setattr(
        "ui.connection.probe_local_engine",
        lambda *_a, **_k: LocalEngineProbe(
            running=True,
            engine_root="http://127.0.0.1:11434",
            models=("qwen3-8b-local:latest",),
            message_zh="本机引擎在跑：已装 1 个模型（qwen3-8b-local:latest）。",
        ),
    )

    app = _fresh_app(monkeypatch, tmp_path)
    _button(app, "检测本机").click().run()

    assert not app.exception, [e.value for e in app.exception]
    success = " ".join(s.value for s in app.success)
    assert "本机引擎在跑" in success, success
    # 检测到的模型要出现在主模型下拉里，省得人手抄模型名
    options = app.sidebar.selectbox(key="cf_model_pick").options
    assert "qwen3-8b-local:latest" in options, options


def test_检测本机失败时给warning不改设置(monkeypatch, tmp_path) -> None:
    from services.llm_probe import LocalEngineProbe

    monkeypatch.setattr(
        "ui.connection.probe_local_engine",
        lambda *_a, **_k: LocalEngineProbe(
            running=False,
            engine_root="http://127.0.0.1:11434",
            message_zh="本机模型服务没有响应：先双击仓库根目录的 `start_local.bat`，再点一次检测。",
        ),
    )

    app = _fresh_app(monkeypatch, tmp_path)
    _button(app, "检测本机").click().run()

    assert not app.exception, [e.value for e in app.exception]
    warnings = " ".join(w.value for w in app.warning)
    assert "start_local.bat" in warnings, warnings
    # 检测只读：不写会话地址（没设过就该还是"没这一项"）
    assert _state(app, "cf_session_base_url", "_missing") in ("_missing", None, "")


def test_清除会话会一并关掉本地开关(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)
    _button(app, "切到本机").click().run()

    _button(app, "清除").click().run()

    assert not app.exception, [e.value for e in app.exception]
    for key in ("cf_session_no_think", "cf_session_json_schema", "cf_session_attach_sources"):
        assert key not in app.session_state, key
    assert "mock" in _sidebar_text(app)


def test_本地开关进缓存键否则换开关还是旧客户端() -> None:
    from config.settings import load_settings
    from dataclasses import replace
    from ui.runtime import flag_fingerprint

    base = load_settings(dotenv="")
    off = flag_fingerprint(base)
    on = flag_fingerprint(
        replace(base, no_think=True, json_schema=True, attach_sources=True)
    )

    assert off != on
    assert len(off) == 12
    # 视觉模型/超时这类"请求参数"变了也要重建，否则客户端会一直用旧设置。
    assert flag_fingerprint(replace(base, vision_model="another-vl")) != off
    assert flag_fingerprint(replace(base, timeout_s=99)) != off
    assert flag_fingerprint(replace(base, max_tokens=3000)) != off


def test_面板里本地说明是纯文字不放控件(monkeypatch, tmp_path) -> None:
    """expander 里放 widget 会被 Streamlit 清值——这里是静态三步说明，守住这个约定。"""
    app = _fresh_app(monkeypatch, tmp_path)

    labels = [b.label for b in app.sidebar.button]
    assert "切到本机" in labels
    assert "检测本机" in labels
    # 只有两个新按钮；输入框仍是原来那几个，没多出「本地模型名」之类的框
    assert sum(1 for x in app.sidebar.text_input if "本地" in x.label) == 0

def test_下拉不会列出本机没装的模型() -> None:
    """本机只装了 qwen3-8b-local 时，不该把 qwen3:8b / qwen3:4b 也列进下拉。

    审计收尾时修的：以前把 LOCAL_DEFAULT_MODELS 全塞进 PRESET_MODELS，
    选到没装的名字会 404。现在兜底只留一个已知可用的名字，其余靠探测结果。
    """
    from ui import connection

    local_presets = [m for m in connection.PRESET_MODELS if m not in (
        "deepseek-chat", "deepseek-reasoner", "deepseek-flash",
    )]
    assert local_presets == [connection.LOCAL_MODEL]
    assert connection.LOCAL_MODEL not in ("qwen3:8b", "qwen3:4b")
