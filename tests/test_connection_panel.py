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
