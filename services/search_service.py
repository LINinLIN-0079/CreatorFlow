"""联网检索 → 候选资料：让模型之外的一步"查资料"留在人的掌控里。

为什么不是一个"自动联网"的开关：
需求书 §4 明确写着「不做用实时抓取的数据冒充市场研究」。所以这里的定位是
**检索助手**：用户给关键词，服务商返回候选（标题/摘要/链接），人逐条勾选，
选中的才入库成为可引用的资料（`source_type = web_search`）。没勾的只是看过。

三种服务形状（`CREATORFLOW_SEARCH_PROVIDER`）：
- `tavily`：`POST {endpoint}`，body 里带 `api_key`（官方形状）；
- `deepseek`：`POST {endpoint}`，`Authorization: Bearer` + `{"query","max_results"}`；
- `custom`：同上，用于任何自建/网关的检索接口；
- `none`（默认）：关闭。关闭时界面只给"自己粘贴一段资料"，一切仍能跑完。

分层：本文件属于 `services/`，不 import `streamlit`；`transport` 只为测试注入。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from config.logging_conf import redact
from config.settings import SEARCH_DEFAULT_ENDPOINTS, Settings
from services import net_audit
from services.errors import ServiceError

__all__ = [
    "DEFAULT_ENDPOINTS",
    "SearchError",
    "SearchHit",
    "SearchOutcome",
    "search_web",
]

# 默认地址只定义一次（在 config.settings 里），这里只是给老调用方留的别名，
# 免得两处各写一份、改一处忘另一处。
DEFAULT_ENDPOINTS = SEARCH_DEFAULT_ENDPOINTS
SEARCH_TIMEOUT_S = 30.0


class SearchError(ServiceError):
    """检索失败；`message_zh` 可直接显示。

    归到 `ServiceError` 名下：界面别处（`ui/editor_page` 等）已经统一按
    `ServiceError` 兜底，检索失败不该是唯一一个"漏网"的异常类型。
    """

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)


# 检索端点只允许这两种协议：`file://` / `ftp://` 既不是检索服务，
# 也可能被用来读取本机文件（比如把端点填成 `file:///c:/...`）。
_ALLOWED_ENDPOINT_SCHEMES = ("http", "https")


def _check_endpoint_scheme(endpoint: str) -> None:
    """校验检索端点协议；不合法就给出中文原因，不发请求。"""
    parsed = urlsplit(endpoint)
    scheme = (parsed.scheme or "").lower()
    shown = endpoint[:120]
    if scheme not in _ALLOWED_ENDPOINT_SCHEMES:
        raise SearchError(
            f"检索端点只允许 http/https 地址（当前是「{scheme or '没有协议'}」）：{shown}。"
            "请把端点改成像 https://api.example.com/search 这样的完整地址。"
        )
    if not parsed.hostname:
        raise SearchError(f"检索端点缺少主机名：{shown}。请填写完整的 http/https 地址。")


def _search_key(settings: Settings) -> str:
    """检索密钥**只认** `search_api_key`，绝不回落到对话密钥。

    为什么必须分开：provider=tavily 时密钥是放进请求 body 发给 api.tavily.com 的；
    一旦回落到 `api_key`，等于把模型服务商的密钥原样交给另一家第三方检索服务。
    所以缺密钥时宁可让检索失败并说清原因，也不静默复用。
    """
    key = (settings.search_api_key or "").strip()
    if not key:
        raise SearchError(
            "搜索需要独立的搜索密钥，不会复用对话密钥。"
            "请配置环境变量 CREATORFLOW_SEARCH_API_KEY，"
            "或在侧栏「模型连接 → 检索密钥」里填写（只存本次会话、不落盘）。"
        )
    # 没密钥时不要发 "Authorization: Bearer "（尾部空格，h11 直接判非法头，
    # 界面只会看到一句 LocalProtocolError，人根本猜不到是缺密钥）。
    if not key.isascii():
        raise SearchError("检索密钥里混入了非 ASCII 字符（可能粘贴了别的文字），请重新填一次。")
    return key


@dataclass(frozen=True, slots=True)
class SearchHit:
    """一条候选资料。`snippet` 是服务商给的摘要，可能为空。"""

    title: str
    url: str
    snippet: str = ""

    def as_source_text(self) -> str:
        """入库时的资料正文：摘要 + 出处。让"这条资料的来源"在正文里也看得见。"""
        parts = [self.snippet.strip()] if self.snippet.strip() else []
        parts.append(f"（检索结果出处：{self.url}）" if self.url else "（检索结果，未提供链接）")
        return "\n\n".join(parts)


@dataclass(frozen=True, slots=True)
class SearchOutcome:
    hits: tuple[SearchHit, ...]
    provider: str
    latency_ms: int
    note: str = ""


def _endpoint(settings: Settings) -> str:
    """实际请求地址。兜底逻辑只写在 Settings.search_endpoint_resolved 里，避免两处判断漂移。"""
    return settings.search_endpoint_resolved


def _parse_hits(payload: Any, limit: int) -> tuple[SearchHit, ...]:
    """把各家形状归一成 `SearchHit`。认不出就返回空——由调用方给出"没有结果"。"""
    items: list[Any] = []
    if isinstance(payload, dict):
        for key in ("results", "data", "items", "organic_results", "documents"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    elif isinstance(payload, list):
        items = payload

    hits: list[SearchHit] = []
    for item in items:
        if isinstance(item, str):
            hits.append(SearchHit(title=item[:120], url=""))
        elif isinstance(item, dict):
            title = item.get("title") or item.get("name") or item.get("heading") or ""
            url = item.get("url") or item.get("link") or item.get("href") or ""
            snippet = (
                item.get("summary")
                or item.get("snippet")
                or item.get("content")
                or item.get("description")
                or item.get("text")
                or ""
            )
            if not (title or snippet):
                continue
            hits.append(
                SearchHit(
                    title=str(title).strip()[:200],
                    url=str(url).strip()[:500],
                    snippet=str(snippet).strip()[:1500],
                )
            )
        if len(hits) >= limit:
            break
    return tuple(hits)


def search_web(
    settings: Settings,
    query: str,
    *,
    max_results: int | None = None,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = SEARCH_TIMEOUT_S,
) -> SearchOutcome:
    """发一次检索请求。关闭时抛 `SearchError`，让界面去引导"粘贴兜底"。"""
    text = query.strip()
    if not text:
        raise SearchError("请先填写检索关键词。")
    if settings.search_provider == "none":
        raise SearchError(
            "联网检索未开启：在侧栏「模型连接 → 联网检索」里选一个服务并填写端点，"
            "或者直接用下面的『粘贴一段资料』。"
        )
    endpoint = _endpoint(settings)
    if not endpoint:
        raise SearchError("检索端点为空：请在「联网检索」里填写接口地址。")
    _check_endpoint_scheme(endpoint)

    limit = max_results or settings.search_max_results
    limit = max(1, min(int(limit), 10))
    key = _search_key(settings)

    if settings.search_provider == "tavily":
        body: dict[str, Any] = {"api_key": key, "query": text, "max_results": limit}
        headers = {"Content-Type": "application/json"}
    elif settings.search_provider == "deepseek":
        # 官方形状（POST /v1/tools/search）：query + count（不是 max_results），
        # 返回 results[]，每条带 snippet / summary / content。need_content=false 省流量。
        body = {"query": text, "count": limit, "need_content": False}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
    else:
        body = {"query": text, "max_results": limit}
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }

    started = time.perf_counter()
    # 「完全本机」锁定时这里抛 GuardTripped：检索天然要出网，拦在这层才算真拦。
    net_audit.check(endpoint, "检索")
    net_audit.record("search", endpoint, note=settings.search_provider)
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.post(endpoint, json=body, headers=headers)
    except httpx.TimeoutException as exc:
        raise SearchError(f"检索超时（>{timeout_s:.0f}s）：稍后重试或换一个端点。") from exc
    except httpx.HTTPError as exc:
        # 带上异常文本：LocalProtocolError 这类"连上了但响应不合法"光看类名没法排查
        # （踩过：界面只写 LocalProtocolError，人不知道该改端点还是改网络）。
        detail = str(exc).strip()[:120]
        suffix = f"：{detail}" if detail else "。"
        raise SearchError(redact(f"无法连接检索端点（{type(exc).__name__}）{suffix}", key)) from exc

    latency = int((time.perf_counter() - started) * 1000)
    if resp.status_code != 200:
        detail = redact(resp.text[:300], key)
        if resp.status_code in (401, 403):
            raise SearchError(f"检索服务拒绝了这个密钥（HTTP {resp.status_code}）。")
        if resp.status_code == 404:
            raise SearchError(f"检索端点不存在（HTTP 404）：{endpoint}。请确认服务与路径。")
        raise SearchError(f"检索失败（HTTP {resp.status_code}）：{detail}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise SearchError("检索返回的不是 JSON：多为端点填错（可能填成了网页地址）。") from exc

    hits = _parse_hits(payload, limit)
    note = "" if hits else "服务返回了 200，但没有解析出结果；可以换关键词或换服务。"
    return SearchOutcome(hits=hits, provider=settings.search_provider, latency_ms=latency, note=note)


# ── 抓正文（POST /v1/tools/fetch）─────────────────────────────────
FETCH_TIMEOUT_S = 45.0
FETCH_CONTENT_LIMIT = 20000


@dataclass(frozen=True, slots=True)
class FetchedPage:
    url: str
    title: str
    content: str
    latency_ms: int = 0
    raw_length: int = 0

    @property
    def truncated(self) -> bool:
        # content 已经截到上限，再拿它比长度永远是 False（F-21）；用抓回原文的长度判断。
        return self.raw_length > FETCH_CONTENT_LIMIT or len(self.content) > FETCH_CONTENT_LIMIT


def fetch_page(
    settings: Settings,
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = FETCH_TIMEOUT_S,
) -> FetchedPage:
    """把一条网页抓成 Markdown 正文（官方 `POST /v1/tools/fetch`）。

    只为"读完再总结"服务：模型需要正文，而不只是标题和摘要。
    """
    target = url.strip()
    if not target:
        raise SearchError("这条结果没有链接，抓不了正文。")
    key = _search_key(settings)

    base = settings.search_endpoint_resolved or ""
    if settings.search_provider == "tavily":
        # Tavily 没有 /fetch（访问就是 404），抓正文用 /extract（F-21）。
        root = base.rsplit("/", 1)[0] if base.endswith("/search") else base.rstrip("/")
        endpoint = root + "/extract"
        body = {"urls": [target]}
    elif "/tools/" in base:
        endpoint = base.rsplit("/tools/", 1)[0] + "/tools/fetch"
        body = {"url": target}
    else:
        endpoint = base.replace("/search", "/fetch") if base.endswith("/search") else base + "/fetch"
        body = {"url": target}
    # 抓取端点是从检索端点推出来的，同样要过协议校验：自定义端点不能填成 file://。
    _check_endpoint_scheme(endpoint)

    started = time.perf_counter()
    net_audit.check(endpoint, "抓取")
    net_audit.record("search", endpoint, note="fetch")
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.post(
                endpoint,
                json=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            )
    except httpx.TimeoutException as exc:
        raise SearchError(f"抓取网页超时（>{timeout_s:.0f}s）：换一条结果试试。") from exc
    except httpx.HTTPError as exc:
        detail = str(exc).strip()[:120]
        raise SearchError(redact(f"无法连接抓取端点（{type(exc).__name__}）：{detail}", key)) from exc

    latency = int((time.perf_counter() - started) * 1000)
    if resp.status_code != 200:
        if resp.status_code in (401, 403):
            raise SearchError(f"抓取服务拒绝了这个密钥（HTTP {resp.status_code}）。")
        raise SearchError(f"抓取失败（HTTP {resp.status_code}）：{redact(resp.text[:200], key)}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise SearchError("抓取返回的不是 JSON：端点可能填错了。") from exc

    if settings.search_provider == "tavily":
        items = payload.get("results") or []
        first = items[0] if items else {}
        raw = str(first.get("raw_content") or first.get("content") or "")
        title = str(first.get("title") or "").strip()
    else:
        raw = str(payload.get("content") or "")
        title = str(payload.get("title") or "").strip()
    if not raw.strip():
        raise SearchError("抓回来的正文是空的：换一条结果，或直接粘贴资料。")
    return FetchedPage(
        url=target,
        title=title,
        content=raw[:FETCH_CONTENT_LIMIT],
        latency_ms=latency,
        raw_length=len(raw),
    )
