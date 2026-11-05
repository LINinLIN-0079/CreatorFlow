"""等 Streamlit 真的起来了，再用**独立浏览器窗口**打开页面（start.bat 拉起的后台小工具）。

为什么需要它：
- `streamlit run` 在**没有 credentials 文件**的机器上会先问邮箱（Welcome to Streamlit!），
  评审机第一次双击就卡在这里。用 `--server.headless true` 可以跳过这个提问，
  但 headless 也就意味着 Streamlit 不会自己开浏览器——所以由这个脚本补上。
- 一启动就 `start http://localhost:8501` 常常打开"无法访问"，因为服务还没 listen；
  这里轮询 /_stcore/health，最多等 40 秒，等到 200 才打开。

为什么不能直接 `webbrowser.open`：
- Streamlit 的页面骨架是 `<html lang="en">`，Edge/Chrome 会判定这是英文页面，
  自动弹出「翻译 英语 页面?」。用户一点翻译，浏览器就把 DOM 换成译文，
  Streamlit 再重渲染时按旧引用删除节点 → `NotFoundError: removeChild`，
  连接面板与生成按钮随之失灵。
- 所以这里优先用 Chrome/Edge 起一个**独立配置的 app 窗口**，并显式关掉翻译功能：
  既不弹翻译气泡，也不污染用户自己的浏览器配置。没有可用的 Chromium 浏览器时，
  才退回系统默认浏览器（此时靠页面里的 lang=zh-CN + notranslate 兜底）。

用法（由 start.bat 调用，失败也不影响主流程）：
    python scripts/open_browser.py 8501
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

HEALTH = "http://127.0.0.1:{port}/_stcore/health"
PAGE = "http://127.0.0.1:{port}"
TIMEOUT_S = 40.0
INTERVAL_S = 0.5

ROOT = Path(__file__).resolve().parents[1]


def _profile_dir() -> Path:
    """浏览器配置放在**用户级缓存目录**，不放 `data/`。

    为什么改（审计 S-12）：`data/` 是「用户数据」——README 教用户「备份就拷
    data/creatorflow.db」「删 data 回全新状态」。把一个几百 MB 的 Chromium 配置
    塞进去，会让备份变重、删 data 也删不干净；而它本质是缓存，不是数据。

    优先级：环境变量 `CREATORFLOW_BROWSER_PROFILE` → `%LOCALAPPDATA%\\CreatorFlow\\browser-profile`
    → 退化为原来的 `data/browser-profile`（LOCALAPPDATA 不存在的极少数环境）。
    """
    override = os.environ.get("CREATORFLOW_BROWSER_PROFILE", "").strip()
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "CreatorFlow" / "browser-profile"
    return ROOT / "data" / "browser-profile"


PROFILE_DIR = _profile_dir()

# 关掉一切会"改页面"的东西：翻译、同步首启弹窗。Edge 与 Chrome 的开关名不同，全都带上。
DISABLE_FEATURES = (
    "Translate",
    "TranslateUI",
    "msEdgeTranslate",
    "EdgeTranslate",
    "msEdgeSyncPromoUI",
    "msEdgeFirstRunExperience",
)


def find_browser() -> str | None:
    """按顺序找 Chrome / Edge 的可执行文件；找不到返回 None。"""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def build_command(exe: str, url: str, profile_dir: Path) -> list[str]:
    """给 Chromium 系浏览器用的启动参数：app 窗口 + 中文 + 关翻译 + 独立配置。"""
    return [
        exe,
        f"--app={url}",
        "--lang=zh-CN",
        f"--disable-features={','.join(DISABLE_FEATURES)}",
        "--disable-sync",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1440,960",
        f"--user-data-dir={profile_dir}",
    ]


def wait_ready(port: int, timeout_s: float = TIMEOUT_S) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(HEALTH.format(port=port), timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(INTERVAL_S)
    return False


def open_page(port: int) -> str:
    """打开页面，返回用的是什么方式（打印出来便于排查）。"""
    url = PAGE.format(port=port)
    exe = find_browser()
    if exe:
        try:
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(
                build_command(exe, url, PROFILE_DIR),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            )
            return f"app-window:{Path(exe).name}"
        except OSError:
            pass
    webbrowser.open(url)
    return "default-browser"


def main(argv: list[str]) -> int:
    port = 8501
    if len(argv) > 1:
        try:
            port = int(argv[1])
        except ValueError:
            return 2
    if not wait_ready(port):
        return 1
    mode = open_page(port)
    print(f"[*] opened via {mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))