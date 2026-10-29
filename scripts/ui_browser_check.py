"""浏览器级冒烟：在真实 Edge/Chrome 里点一遍 CreatorFlow 的主要路径。

为什么需要它：`streamlit.testing.AppTest` 能验证"点得动"，但验证不了
真实浏览器里的渲染、下载按钮、CSS、横向滚动这些只有人眼会碰到的问题——
本项目 P4 的导出崩溃（`'str' object has no attribute 'value'`）就是 AppTest 没抓到、
一进浏览器点一下才暴露的。

用法（需要浏览器以调试端口启动，脚本会自己拉起一个独立窗口）：

    uv run python scripts/ui_browser_check.py            # 全流程 + 截图
    uv run python scripts/ui_browser_check.py --keep     # 保留浏览器窗口

依赖：websocket-client（dev 依赖）、本机 Edge/Chrome。
截图输出到 `build/ui-test/`，不入库。
"""

from __future__ import annotations

import argparse
import base64
import json
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "build" / "ui-test"
PORT = 8501
CDP = 9222
PROFILE = ROOT / "build" / "edge-test"

BROWSERS = [
    pathlib.Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    pathlib.Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    pathlib.Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]
FLAGS = [
    "--app=http://127.0.0.1:8501",
    "--window-position=60,60",
    "--window-size=1400,900",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "--disable-features=msEdgeTranslate,TranslateUI,msEdgeSyncPromoUI",
    f"--remote-debugging-port={CDP}",
]


def _http(url: str, timeout: float = 3.0) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本机端口
        return resp.read().decode("utf-8", "replace")


def _wait(url: str, timeout: float = 30.0, want: str = "ok") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if want in _http(url):
                return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.4)
    return False


def launch_browser() -> subprocess.Popen | None:
    exe = next((p for p in BROWSERS if p.exists()), None)
    if exe is None:
        raise SystemExit("没找到 Edge / Chrome，无法做浏览器级检查")
    if _wait(f"http://127.0.0.1:{CDP}/json/version", 1.0, "Browser"):
        return None  # 已经有调试端口的浏览器在跑
    return subprocess.Popen(
        [str(exe), f"--user-data-dir={PROFILE}", *FLAGS],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class Driver:
    def __init__(self) -> None:
        try:
            import websocket  # noqa: PLC0415 - 可选依赖，只在需要时导入
        except ImportError as exc:  # pragma: no cover - 环境问题
            raise SystemExit(
                "缺少 websocket-client：uv pip install websocket-client"
            ) from exc
        self._wsmod = websocket
        targets = json.loads(_http(f"http://127.0.0.1:{CDP}/json/list"))
        pages = [t for t in targets if t.get("type") == "page" and str(PORT) in t.get("url", "")]
        if not pages:
            raise SystemExit("调试端口的浏览器里没有 CreatorFlow 页面")
        self.ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"], timeout=40)
        self.n = 0

    def _cmd(self, method: str, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                return msg

    def _js(self, body: str):
        res = self._cmd(
            "Runtime.evaluate", expression=f"(()=>{{{body}}})()", returnByValue=True
        )
        if "exceptionDetails" in res.get("result", {}):
            raise RuntimeError(res["result"]["exceptionDetails"])
        return res["result"]["result"].get("value")

    def text(self) -> str:
        return self._js("return document.body.innerText") or ""

    def click_radio(self, needle: str) -> bool:
        return bool(
            self._js(
                "const ls=Array.from(document.querySelectorAll('[role=\"radiogroup\"] label'));"
                f"const t=ls.find(l=>l.innerText.includes({json.dumps(needle)}));"
                "if(!t)return false;t.click();return true;"
            )
        )

    def click_button(self, needle: str) -> bool:
        return bool(
            self._js(
                "const bs=Array.from(document.querySelectorAll('button'));"
                f"const b=bs.find(x=>x.innerText.includes({json.dumps(needle)}));"
                "if(!b)return false;b.click();return true;"
            )
        )

    def wait_text(self, needle: str, timeout: float = 90.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if needle in self.text():
                return True
            time.sleep(0.4)
        return False

    def errors(self) -> list[str]:
        """页面上 Streamlit 的异常提示（有就是坏了）。"""
        return self._js(
            "return Array.from(document.querySelectorAll('[data-testid=\"stException\"]'))"
            ".map(e=>e.innerText.split('\\n')[0].slice(0,120))"
        ) or []

    def shot(self, name: str) -> pathlib.Path:
        res = self._cmd("Page.captureScreenshot", format="png", captureBeyondViewport=False)
        path = OUT / f"{name}.png"
        path.write_bytes(base64.b64decode(res["result"]["data"]))
        return path

    def close(self) -> None:
        self.ws.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="结束后不关浏览器")
    args = parser.parse_args()

    if not _wait(f"http://127.0.0.1:{PORT}/_stcore/health", 2.0):
        print(f"✗ {PORT} 上没有 CreatorFlow，先跑 start.bat 或 streamlit run app.py")
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    proc = launch_browser()
    if not _wait(f"http://127.0.0.1:{CDP}/json/version", 30.0, "Browser"):
        print("✗ 浏览器调试端口没起来")
        return 1

    d = Driver()
    failures: list[str] = []

    def check(label: str, ok: bool) -> None:
        print(("✓ " if ok else "✗ ") + label)
        if not ok:
            failures.append(label)

    try:
        time.sleep(4)
        check("① 页有项目与资料", d.wait_text("项目与资料", 45))
        check("① 页有离线演示提示", "离线演示模式" in d.text())
        d.shot("01-page1")

        check("点 ② 策略工作台", d.click_radio("策略工作台"))
        check("② 页认得出当前项目", d.wait_text("当前项目：", 30))
        d.shot("02-page2")
        if d.click_button("生成新版本策略") or d.click_button("生成传播策略"):
            check("② 页生成出策略", d.wait_text("内容支柱", 120))
        d.shot("03-page2-strategy")

        check("点 ③ 内容编辑与审核", d.click_radio("内容编辑与审核"))
        check("③ 页有主张可审核", d.wait_text("确认无误", 30))
        d.shot("04-page3")
        check("点「确认无误」", d.click_button("确认无误"))
        time.sleep(2.5)
        check("确认后状态变已确认", "已确认" in d.text())
        d.shot("05-page3-confirmed")

        check("点 ④ 导出与历史", d.click_radio("导出与历史"))
        check("④ 页有导出按钮", d.wait_text("生成 Markdown 导出", 30))
        d.shot("06-page4")
        check("点导出", d.click_button("生成 Markdown 导出"))
        check("导出成功并给下载按钮", d.wait_text("下载这份 Markdown", 90))
        d.shot("07-page4-exported")

        page_errors = d.errors()
        check("全程无前端异常", not page_errors)
        for err in page_errors:
            print("   页面异常：", err)
        print(f"截图：{OUT}")
    finally:
        d.close()
        if proc is not None and not args.keep:
            proc.terminate()

    print("\n结论：", "全绿" if not failures else f"{len(failures)} 项失败 -> {failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
