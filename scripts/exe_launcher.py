"""CreatorFlow 桌面版入口（给 PyInstaller 用；源码下 `python scripts/exe_launcher.py` 也能跑）。

双击 exe 之后做的事，和 start.bat 完全一样，只是不需要机器上先有 Python：

1. 把工作目录定到 **exe 旁边**——data/、exports/、logs/ 都落在那里，
   整个文件夹搬走能连数据一起搬，删掉文件夹就等于卸载；
2. 挑一个空闲端口（复用 scripts/pick_port.py 的判据，不写第二份）；
3. 后台线程等 /_stcore/health 通过再开浏览器（复用 scripts/open_browser.py，
   它用独立配置的 Chrome/Edge app 窗口并关掉了网页翻译）；
4. 前台起 Streamlit；关掉控制台窗口 = 停服务。

**为什么不用 `.streamlit/config.toml`**：单文件 exe 展开在临时目录，旁边没有这个
目录，Streamlit 读不到。所以关键几项在这里用 `STREAMLIT_*` 环境变量钉死，值与仓库
里的 `config.toml` 一致：只监听 127.0.0.1（无认证的应用不能出现在局域网）、
关掉使用统计、关掉 developmentMode（否则它会去找前端源码目录）、关掉文件监控
（代码在 exe 里不会变，watchdog 只会白跑）。
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import webbrowser
from pathlib import Path

APP_NAME = "CreatorFlow"


def _exe_dir() -> Path:
    """可写目录：exe 所在文件夹（源码运行时是仓库根）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _bundle_dir() -> Path:
    """只读资源目录：单文件 exe 是临时解压目录（_MEIPASS），源码下等于仓库根。"""
    return Path(getattr(sys, "_MEIPASS", _exe_dir()))


def _data_dir(workdir: Path) -> Path:
    """横幅里报的目录必须和真正落盘的地方一致：环境变量与 creatorflow.home 都算数。"""
    try:
        from config.settings import load_settings

        return load_settings().data_dir
    except Exception:  # 配置坏了也别让人看不到横幅，app.py 自己会报得清楚楚
        return workdir / "data"


def _streamlit_env(port: int) -> dict[str, str]:
    """固定 Streamlit 的配置。

    名称规则：TOML 里的 `[server] address` → `STREAMLIT_SERVER_ADDRESS`
    （驼峰转下划线、全大写）。这里只放"不能让人误改"的几项，
    主题色与仓库 config.toml 对齐，避免 exe 版和源码版看起来是两套 UI。
    """
    return {
        "STREAMLIT_SERVER_ADDRESS": "127.0.0.1",  # 只绑回环：应用没有认证
        "STREAMLIT_SERVER_PORT": str(port),
        "STREAMLIT_SERVER_HEADLESS": "true",  # 跳过首次运行的邮箱提问
        "STREAMLIT_SERVER_FILE_WATCHER_TYPE": "none",
        "STREAMLIT_SERVER_RUN_ON_SAVE": "false",
        "STREAMLIT_SERVER_ENABLE_STATIC_SERVING": "false",
        "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
        "STREAMLIT_GLOBAL_DEVELOPMENT_MODE": "false",  # 否则会找前端源码目录
        "STREAMLIT_CLIENT_TOOLBAR_MODE": "minimal",  # 别出现 Deploy 之类的开发入口
        "STREAMLIT_THEME_BASE": "light",
        "STREAMLIT_THEME_PRIMARY_COLOR": "#17140D",
        "STREAMLIT_THEME_BACKGROUND_COLOR": "#E8E1D2",
        "STREAMLIT_THEME_SECONDARY_BACKGROUND_COLOR": "#DDD4C0",
        "STREAMLIT_THEME_TEXT_COLOR": "#17140D",
        "STREAMLIT_THEME_FONT": "sans serif",
    }


def _open_browser_when_ready(port: int) -> None:
    """等健康检查通过再开浏览器；没有 Chromium 浏览器时退回系统默认。

    `CREATORFLOW_NO_BROWSER=1` 时不开窗口（打包冒烟测试、或自己已经开着页面时用）。
    """
    if os.environ.get("CREATORFLOW_NO_BROWSER") == "1":
        return

    def run() -> None:
        try:
            # 这两个小工具被平铺到包根（见 CreatorFlow.spec 的 datas），
            # 所以是顶层 import，不是 scripts.xxx —— 少一层包没有 __init__.py 的麻烦。
            from open_browser import main as open_browser_main
        except Exception:  # 打包漏了脚本也不能连累主流程
            webbrowser.open(f"http://127.0.0.1:{port}")
            return
        open_browser_main(["open_browser", str(port)])

    threading.Thread(target=run, daemon=True).start()


def main() -> int:
    # 打包后 Streamlit 可能 spawn 子进程；没有这一行，子进程会把整个应用再起一遍。
    multiprocessing.freeze_support()

    workdir = _exe_dir()
    os.chdir(workdir)
    bundle = _bundle_dir()
    # pick_port / open_browser 是随包平铺的普通 .py，运行时导入要靠这一行。
    sys.path.insert(0, str(bundle))

    from pick_port import pick_port  # 与 start.bat 同一套判据

    port = pick_port()
    os.environ.update(_streamlit_env(port))

    app_py = bundle / "app.py"
    if not app_py.is_file():
        print(f"[x] 找不到 app.py：{app_py}")
        return 1

    print("=" * 46)
    print(f"  {APP_NAME} · 本地运行")
    print(f"  地址 http://127.0.0.1:{port}")
    print(f"  数据 {_data_dir(workdir)}")
    print("  关掉这个窗口 = 停止服务")
    print("=" * 46)

    _open_browser_when_ready(port)

    from streamlit.web import cli as stcli

    sys.argv = [
        "streamlit",
        "run",
        str(app_py),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--global.developmentMode",
        "false",
        "--browser.gatherUsageStats",
        "false",
    ]
    return int(stcli.main())


if __name__ == "__main__":
    raise SystemExit(main())
