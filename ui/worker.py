"""把耗时的生成动作放到后台线程：界面能看进度，也能中途停下。

Streamlit 的每一轮脚本都在主线程里跑。模型一次调用要几十秒，如果直接在按钮
分支里等，那几十秒里进度条不动、「停止」也点不了，看着像卡死。

这里的做法：
- 任务跑在 `threading.Thread` 里，只写 `st.session_state` 里的一个普通 dict
  （线程里一律不碰 `st.*`，那些调用只在脚本线程里合法）；
- 界面每 `POLL_SECONDS` 秒重跑一次读这个 dict，画进度；
- 取消 = 置一个 `threading.Event`，任务在两条消息之间检查它。

取消只保证「不再开始下一条」。已经发出去的那一次请求没法撤回——把这一点
写在按钮旁边，比让按钮看起来万能更诚实。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import streamlit as st

_KEY = "cf_job"
POLL_SECONDS = 0.3

_ACTIVE = frozenset({"running", "cancelling"})


def current() -> dict | None:
    job = st.session_state.get(_KEY)
    return job if isinstance(job, dict) else None


def busy() -> bool:
    job = current()
    return bool(job and job.get("status") in _ACTIVE)


def start(label: str, run: Callable[[dict], object]) -> dict:
    """起一个后台任务。`run` 收到 job dict，可写 `done/total/note`。"""
    job: dict = {
        "label": label,
        "status": "running",
        "done": 0,
        "total": 0,
        "note": "",
        "result": None,
        "error": "",
        "cancel": threading.Event(),
        "started": time.monotonic(),
    }
    st.session_state[_KEY] = job

    def target() -> None:
        try:
            job["result"] = run(job)
        except Exception as exc:  # noqa: BLE001 - 后台线程里的异常必须自己收好
            job["error"] = str(exc) or type(exc).__name__
            job["status"] = "failed"
        else:
            if job["cancel"].is_set():
                job["status"] = "cancelled"
            elif job["status"] == "running":
                job["status"] = "done"

    threading.Thread(target=target, name="cf-worker", daemon=True).start()
    return job


def cancel(job: dict) -> None:
    job["cancel"].set()
    if job.get("status") == "running":
        job["status"] = "cancelling"


def finish() -> dict | None:
    """取走已结束的任务（每个任务只取一次）。"""
    job = current()
    if job is not None and job.get("status") in _ACTIVE:
        return None
    return st.session_state.pop(_KEY, None)


def elapsed(job: dict) -> float:
    return max(0.0, time.monotonic() - float(job.get("started", time.monotonic())))
