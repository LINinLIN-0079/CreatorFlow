"""启动脚本打开浏览器的方式：必须是"关掉翻译的独立窗口"，不能是默认浏览器裸开。

背景：双击 start.bat 后如果落到用户默认浏览器，Streamlit 骨架 lang="en" 会触发自动翻译，
用户一点翻译就把 DOM 换掉，Streamlit 重渲染报 removeChild，连接面板跟着失灵。
"""

from __future__ import annotations

from pathlib import Path

from scripts import open_browser


def _exe() -> str:
    return r"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"


def test_启动参数会关掉翻译并声明中文() -> None:
    cmd = open_browser.build_command(_exe(), "http://127.0.0.1:8501", Path("data/browser-profile"))

    assert cmd[0] == _exe()
    assert any(arg.startswith("--app=http://127.0.0.1:8501") for arg in cmd), "必须是 app 窗口"
    assert "--lang=zh-CN" in cmd

    features = [arg for arg in cmd if arg.startswith("--disable-features=")][0]
    for flag in ("Translate", "TranslateUI", "msEdgeTranslate", "EdgeTranslate"):
        assert flag in features, f"{flag} 必须被禁用，否则会弹翻译并改坏页面"


def test_用独立配置目录避免污染用户浏览器() -> None:
    cmd = open_browser.build_command(_exe(), "http://127.0.0.1:8501", Path("data/browser-profile"))
    profile = [arg for arg in cmd if arg.startswith("--user-data-dir=")][0]
    assert "browser-profile" in profile
    assert "--no-first-run" in cmd and "--no-default-browser-check" in cmd


def test_配置目录是绝对路径且不在用户数据目录里(monkeypatch) -> None:
    """审计 S-12：配置是缓存，不该塞进 data/（那是「备份/清空」的对象）。"""
    monkeypatch.delenv("CREATORFLOW_BROWSER_PROFILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\tester\AppData\Local")
    assert open_browser._profile_dir() == Path(
        r"C:\Users\tester\AppData\Local\CreatorFlow\browser-profile"
    )
    # 没有 LOCALAPPDATA 的极端环境才退回包内 data/（保持可用，不至于崩）。
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert open_browser._profile_dir() == open_browser.ROOT / "data" / "browser-profile"
    assert open_browser.PROFILE_DIR.is_absolute()


def test_配置目录可以被环境变量覆盖(monkeypatch) -> None:
    monkeypatch.setenv("CREATORFLOW_BROWSER_PROFILE", r"D:\tmp\cf-profile")
    assert open_browser._profile_dir() == Path(r"D:\tmp\cf-profile")


def test_找不到浏览器时退回系统默认并如实报告(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(open_browser, "find_browser", lambda: None)
    monkeypatch.setattr(open_browser.webbrowser, "open", lambda url: opened.append(url) or True)

    mode = open_browser.open_page(8517)

    assert mode == "default-browser"
    assert opened == ["http://127.0.0.1:8517"]


def test_浏览器启动失败也要退回默认(monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(open_browser, "find_browser", lambda: _exe())
    monkeypatch.setattr(open_browser, "PROFILE_DIR", Path("build/_profile"))
    monkeypatch.setattr(
        open_browser.subprocess,
        "Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("nope")),
    )
    monkeypatch.setattr(open_browser.webbrowser, "open", lambda url: opened.append(url) or True)

    assert open_browser.open_page(8518) == "default-browser"
    assert opened == ["http://127.0.0.1:8518"]
