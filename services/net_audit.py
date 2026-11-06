"""出网审计：本次运行到底把什么东西发出去了。

为什么需要它
------------
这个项目的卖点是「数据不出本机」，但一句话的承诺没有说服力——甲方市场部要的是
**能当场看的东西**：这次运行发了几次请求、发到哪个域名、有没有一次是往外发的。
所以这里不写日志文件，只在进程内存里记一本流水账，界面上直接读它。

设计取舍
--------
- **只记内存，不落盘**：写盘就会把「目标域名 + 时间 + 用途」变成新的泄露面，
  而且用户关掉标签页就失效本来就是本项目的立场。
- **进程级而非会话级**：Streamlit 每个浏览器会话都有独立 session_state，但出网是
  进程行为；按进程记账才不会出现「A 会话跑了模型、B 会话显示 0 次」这种假账。
  界面文案因此写「本次运行」而不是「本次会话」。
- **守卫可强制**：`set_guard(True)` 之后，非本机地址的请求会在发出前被拦下并计数。
  这也是「完全本机」开关不是装饰的原因——拦在 `_call_live` / `search_service`
  这两个唯一的出口上，其他地方绕不过去。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from services.errors import ServiceError

__all__ = [
    "Blocked",
    "Entry",
    "GuardTripped",
    "Summary",
    "clear",
    "guard_enabled",
    "host_of",
    "is_local_host",
    "record",
    "record_blocked",
    "reset",
    "set_guard",
    "summary",
]

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


class GuardTripped(ServiceError):
    """「完全本机」已锁定时，仍有人试图往外发请求。

    继承 `ServiceError`：页面早就在 catch 它并按 `message_zh` 显示，
    不需要为这个守卫再增加一条错误处理分支（否则会以堆栈形式糊到界面上）。
    """

    def __init__(self, host: str, kind: str) -> None:
        super().__init__(
            f"「完全本机」已锁定，已拦下这次发往 {host} 的{kind}请求。"
            "要发出去，先在侧栏关掉这个开关——不会替你偷偷放行。"
        )
        self.host = host
        self.kind = kind


@dataclass(frozen=True, slots=True)
class Entry:
    kind: str  # "llm" / "search" / "other"
    host: str
    local: bool
    at: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class Blocked:
    kind: str
    host: str
    at: str


@dataclass(frozen=True, slots=True)
class Summary:
    total: int
    outbound: int
    local: int
    blocked: int
    hosts: tuple[tuple[str, int], ...]

    @property
    def zero_outbound(self) -> bool:
        return self.outbound == 0


_LOCK = threading.Lock()
_ENTRIES: list[Entry] = []
_BLOCKED: list[Blocked] = []
_GUARD = False


def host_of(url: str) -> str:
    """从 URL 里取 host；取不到就原样返回（宁可显示怪东西，也不假装是本机）。"""
    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text if "//" in text else f"//{text}")
    return (parts.hostname or "").lower()


def is_local_host(host: str) -> bool:
    return (host or "").strip().lower() in _LOCAL_HOSTS


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def set_guard(enabled: bool) -> None:
    global _GUARD
    with _LOCK:
        _GUARD = bool(enabled)


def guard_enabled() -> bool:
    with _LOCK:
        return _GUARD


def check(url: str, kind: str = "请求") -> None:
    """发请求前调用：守卫开着且目标不是本机，就计数并抛错。"""
    host = host_of(url)
    if not guard_enabled() or is_local_host(host):
        return
    record_blocked(kind, url)
    raise GuardTripped(host or url, kind)


def record(kind: str, url: str, *, note: str = "") -> Entry:
    host = host_of(url)
    entry = Entry(kind=kind, host=host, local=is_local_host(host), at=_now(), note=note)
    with _LOCK:
        _ENTRIES.append(entry)
    return entry


def record_blocked(kind: str, url: str) -> None:
    host = host_of(url)
    with _LOCK:
        _BLOCKED.append(Blocked(kind=kind, host=host, at=_now()))


def summary() -> Summary:
    with _LOCK:
        entries = list(_ENTRIES)
        blocked = len(_BLOCKED)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.host or "（未识别）"] = counts.get(entry.host or "（未识别）", 0) + 1
    hosts = tuple(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    local = sum(1 for e in entries if e.local)
    return Summary(
        total=len(entries),
        outbound=len(entries) - local,
        local=local,
        blocked=blocked,
        hosts=hosts,
    )


def entries() -> tuple[Entry, ...]:
    with _LOCK:
        return tuple(_ENTRIES)


def blocked() -> tuple[Blocked, ...]:
    with _LOCK:
        return tuple(_BLOCKED)


def clear() -> None:
    """清空流水账（不改变守卫状态）。界面上的「清零重记」用它。"""
    reset()


def reset() -> None:
    global _ENTRIES, _BLOCKED
    with _LOCK:
        _ENTRIES = []
        _BLOCKED = []
