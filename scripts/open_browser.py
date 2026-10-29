"""等 Streamlit 真的起来了，再打开浏览器（start.bat 拉起的后台小工具）。

为什么需要它：
- `streamlit run` 在**没有 credentials 文件**的机器上会先问邮箱（Welcome to Streamlit!），
  评审机第一次双击就卡在这里。用 `--server.headless true` 可以跳过这个提问，
  但 headless 也就意味着 Streamlit 不会自己开浏览器——所以由这个脚本补上。
- 一启动就 `start http://localhost:8501` 常常打开"无法访问"，因为服务还没 listen；
  这里轮询 /_stcore/health，最多等 40 秒，等到 200 才打开。

用法（由 start.bat 调用，失败也不影响主流程）：
    python scripts/open_browser.py 8501
"""

from __future__ import annotations

import sys
import time
import urllib.request
import webbrowser

HEALTH = "http://127.0.0.1:{port}/_stcore/health"
PAGE = "http://localhost:{port}"
TIMEOUT_S = 40.0
INTERVAL_S = 0.5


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


def main(argv: list[str]) -> int:
    port = 8501
    if len(argv) > 1:
        try:
            port = int(argv[1])
        except ValueError:
            return 2
    if not wait_ready(port):
        # 没起来就悄悄退出：主窗口（start.bat）里会有 Streamlit 自己的报错
        return 1
    webbrowser.open(PAGE.format(port=port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
