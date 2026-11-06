"""L5 冒烟：用 Streamlit 官方 AppTest 真跑一遍 `app.py`。

这比 `curl` 首页更强——它执行脚本、渲染页面、能捕获异常。
门禁 G0 的"进首页且显示离线提示"就靠这几条断言来证明。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parent.parent / "app.py"


def _fresh_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppTest:
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    return app


def test_无密钥启动不抛异常且进首页(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    assert not app.exception, [e.value for e in app.exception]
    assert app.title, "首页应有标题"
    assert "项目与资料" in app.title[0].value


def test_首页显示离线演示提示(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    infos = " ".join(element.value for element in app.info)
    assert "离线演示" in infos, f"应提示离线演示模式，实际：{infos!r}"


def test_四个页面都能渲染(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    for label, expected in [
        ("② 策略工作台", "策略工作台"),
        ("③ 内容编辑与审核", "内容编辑与审核"),
        ("④ 信息图谱", "信息图谱"),
    ("⑤ 导出与历史", "导出与历史"),
        ("① 项目与资料", "项目与资料"),
    ]:
        # 每轮重新取控件：AppTest 的元素绑定在上一棵树上的 widget id，
        # 页面切换后旧对象可能指向已不存在的 id（stale element）。
        app.sidebar.radio[0].set_value(label).run()
        assert not app.exception, f"{label} 渲染异常：{[e.value for e in app.exception]}"
        assert expected in app.title[0].value


def test_侧栏展示当前模式与模型(monkeypatch, tmp_path) -> None:
    app = _fresh_app(monkeypatch, tmp_path)

    captions = " ".join(c.value for c in app.sidebar.caption)
    assert "mock" in captions
    assert "deepseek-chat" in captions


def test_重复的页面参数不会让整页崩掉() -> None:
    """?page=a&page=b 在 Streamlit 里是 list；直接查 dict 会 TypeError。"""
    import app as app_module

    assert app_module._page_index(["① 项目与资料", "② 策略工作台"]) == 0
    assert app_module._page_index(["③ 内容编辑与审核"]) == 2
    assert app_module._page_index([]) == 0
    assert app_module._page_index("⑤ 导出与历史") == 4
    assert app_module._page_index("不存在的页") == 0
