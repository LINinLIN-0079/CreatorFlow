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
  这也是「完全本机」开关不是装饰的原因——拦在 `_call_live` 这个唯一的出网出口上，
  其他地方绕不过去（将来若接入检索服务，也必须走同一个出口）。
"""

from __future__ import annotations

import ipaddress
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
    try:
        parts = urlsplit(text if "//" in text else f"//{text}")
    except ValueError:
        # 畸形 URL（如 "http://["）：urlsplit 会抛 ValueError，与 ui 侧 _is_local_url 同口径兜底。
        return text
    return (parts.hostname or "").lower()


def _normalize_host(host: str) -> str:
    text = (host or "").strip().lower()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return text.rstrip(".") if text not in {".", ""} else text


def is_local_host(host: str) -> bool:
    """是不是连本机。

    不能只比四个字面量：127.0.0.0/8 整个网段都是环回，::ffff:127.0.0.1 是 IPv4 映射写法，
    localhost. 带根点也指本机，0.0.0.0/:: 是"未指定"（连自己）。按字符串精确比对时，
    这些等价写法会被判成"外发"——勾着「完全本机」连本机模型的人反而被自己的守卫拦下。
    """
    text = _normalize_host(host)
    if not text:
        return False
    if text in _LOCAL_HOSTS:
        return True
    if text.startswith("::ffff:"):
        text = text[len("::ffff:") :]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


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


def reset() -> None:
    """清空流水账（不改变守卫状态）。界面上的「清零重记」用它。"""
    global _ENTRIES, _BLOCKED
    with _LOCK:
        _ENTRIES = []
        _BLOCKED = []
