"""CDP 驱动：在真实浏览器里验证「模型连接」面板（一次性 dev 检查，不进发布包）。

只做四步，全部真点：展开面板 → 用 Input.insertText 键入 key → 点『应用』
→ 读侧栏文案并截图；再点『清除』回到 mock。不做网络请求（key 是假的）。
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "ui-test"
OUT.mkdir(parents=True, exist_ok=True)
FAKE_KEY = "sk-demo-fake-key-9f8e7d6c"


def page_ws() -> str:
    for _ in range(30):
        try:
            targets = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json/list", timeout=3))
            for t in targets:
                if t["type"] == "page" and "8501" in t.get("url", ""):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit("找不到 8501 的页面目标，请确认 Edge 带 --remote-debugging-port=9222 启动")


class Driver:
    def __init__(self, ws_url: str) -> None:
        self.ws = websocket.create_connection(ws_url, timeout=40)
        self._id = 0

    def cmd(self, method: str, **params):
        self._id += 1
        mine = self._id
        self.ws.send(json.dumps({"id": mine, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mine:
                return msg

    def js(self, expr: str):
        r = self.cmd("Runtime.evaluate", expression=expr, returnByValue=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            return {"error": res["exceptionDetails"].get("text")}
        return res.get("result", {}).get("value")

    def wait(self, expr: str, timeout: float = 25.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.js(expr):
                return True
            time.sleep(0.3)
        return False

    def shot(self, name: str) -> Path:
        r = self.cmd("Page.captureScreenshot", format="png")
        data = base64.b64decode(r["result"]["data"])
        path = OUT / name
        path.write_bytes(data)
        return path

    def click_button(self, text: str) -> bool:
        # 用 textContent 而不是 innerText：面板收起时按钮仍在 DOM 里但不可见，
        # innerText 会返回空串，导致"找不到按钮"的假失败。
        #
        # 为什么要重试：Streamlit 每次 rerun 会先渲染骨架占位（那时按钮 textContent 是空串），
        # 再过一帧才换成真按钮。上一版只查一次，恰好在骨架期就报"找不到按钮"。
        expr = (
            "(() => {const b=[...document.querySelectorAll('button')].find("
            f"e=>e.textContent.trim()==={text!r}); if(!b) return false; b.click(); return true;}})()"
        )
        for _ in range(40):
            if self.js(expr):
                return True
            time.sleep(0.1)
        return False


def main() -> int:
    d = Driver(page_ws())
    d.cmd("Page.enable")
    d.cmd("Page.reload", ignoreCache=True)
    assert d.wait("!!document.querySelector('[data-testid=\"stSidebar\"]')", 30), "侧栏没渲染出来"
    time.sleep(2.5)

    print("expander:", d.js(
        "Array.from(document.querySelectorAll('summary')).map(s=>s.innerText.trim())"
    ))

    # 1) 展开连接面板
    def open_panel() -> None:
        """面板每次重跑会收起（expander 的展开状态不跨 rerun 保留），要重新点开。"""
        if d.js("!!document.querySelector('input[type=\"password\"]')"):
            return
        d.js(
            "(() => {const s=[...document.querySelectorAll('summary')].find("
            "e=>e.innerText.includes('模型连接')); if(s) s.click();})()"
        )
        assert d.wait("!!document.querySelector('input[type=\"password\"]')", 20), "API Key 输入框没出现"

    opened = d.js(
        "(() => {const s=[...document.querySelectorAll('summary')].find("
        "e=>e.innerText.includes('模型连接')); if(!s) return 'no-summary'; s.click(); return 'clicked';})()"
    )
    print("expand:", opened)
    assert d.wait("!!document.querySelector('input[type=\"password\"]')", 20), "API Key 输入框没出现"

    # 2) 键入 key（React 认 insertText；必须再敲 Enter 让 Streamlit 提交 widget 值，
    #    否则点『应用』时服务端拿到的还是空字符串——这是 Streamlit 的提交时机）
    d.js("document.querySelector('input[type=\"password\"]').focus()")
    time.sleep(0.4)
    d.cmd("Input.insertText", text=FAKE_KEY)
    time.sleep(0.4)
    for kind in ("keyDown", "keyUp"):
        d.cmd(
            "Input.dispatchKeyEvent",
            type=kind,
            key="Enter",
            code="Enter",
            windowsVirtualKeyCode=13,
            nativeVirtualKeyCode=13,
        )
    time.sleep(1.5)
    typed = d.js("document.querySelector('input[type=\"password\"]').value")
    print("typed:", typed)
    before = d.shot("08-connection-filled.png")

    # 3) 应用
    assert d.click_button("应用"), "找不到『应用』按钮"
    assert d.wait("document.body.innerText.includes('密钥来自本次会话')", 25), "应用后模式没有切到会话密钥"
    time.sleep(1.5)
    open_panel()  # 重跑后面板会收起，重新展开才能读到遮码与按钮
    time.sleep(1.0)
    text = d.js("document.querySelector('[data-testid=\"stSidebar\"]').textContent")
    print("sidebar:", " | ".join(x for x in text.splitlines() if x.strip())[:600])
    applied = d.shot("09-connection-applied.png")

    live_ok = "live" in text and "本次会话" in text
    masked_ok = "sk-…" in text and FAKE_KEY not in text

    # 4) 清除
    assert d.click_button("清除"), "找不到『清除』按钮"
    assert d.wait("document.body.innerText.includes('未配置密钥')", 25), "清除后没有回到未配置状态"
    time.sleep(1.2)
    text2 = d.js("document.querySelector('[data-testid=\"stSidebar\"]').textContent")
    cleared = d.shot("10-connection-cleared.png")
    cleared_ok = "mock" in text2 and "未配置密钥" in text2

    for p in (before, applied, cleared):
        print("shot:", p, p.stat().st_size, "bytes")
    print("RESULT live:", live_ok, "masked:", masked_ok, "cleared:", cleared_ok)

    return 0 if (live_ok and masked_ok and cleared_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
