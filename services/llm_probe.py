"""连接自检：发一次最小请求，判断"这个密钥现在能不能用"。

只给 UI 的「模型连接」面板用。刻意做成**一次性探测**：
不带重试、不带主流程的错误分类逻辑（那是 `services.llm_client` 的事），
因为这里的目标是"10 秒内告诉人网络/密钥/额度哪一环不对"。

安全约定：
- key 只进请求头，不进日志、不进异常文本、不进返回值；
- 返回给界面的文案一律经 `redact()` 处理。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace

import httpx

from config.logging_conf import redact
from config.settings import Settings
from core.enums import ERROR_HINTS_ZH, LlmErrorClass

__all__ = ["ProbeResult", "mask_key", "probe_connection"]

PROBE_TIMEOUT_S = 10.0
PROBE_MAX_TOKENS = 8


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """探测结果。`ok=False` 时 `message_zh` 一定是可以直接给人看的中文。"""

    ok: bool
    mode: str
    message_zh: str
    latency_ms: int = 0
    error_class: str | None = None
    http_status: int | None = None


def mask_key(key: str) -> str:
    """sk-abcdefghijklmnop → sk-…mnop；太短的整段打码。"""
    key = (key or "").strip()
    if not key:
        return "（未配置）"
    if len(key) <= 8:
        return "…"
    head = "sk-" if key.startswith("sk-") else ""
    return f"{head}…{key[-4:]}"


def _fail(
    settings: Settings, error_class: LlmErrorClass, message: str, *, http_status: int | None = None,
    latency_ms: int = 0,
) -> ProbeResult:
    return ProbeResult(
        ok=False,
        mode=settings.effective_mode,
        message_zh=redact(message, settings.api_key),
        latency_ms=latency_ms,
        error_class=error_class.value,
        http_status=http_status,
    )


def probe_connection(
    settings: Settings,
    *,
    timeout_s: float = PROBE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> ProbeResult:
    """探测一次。`transport` 只为测试注入，生产不传。"""
    if settings.effective_mode != "live" or not settings.api_key:
        return ProbeResult(
            ok=False,
            mode=settings.effective_mode,
            message_zh="当前是离线演示模式（没有可用密钥），不需要连接；填入密钥并应用后可测试。",
        )

    url = settings.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.model,
        "messages": [{"role": "user", "content": "回复 OK 两个字母即可"}],
        "max_tokens": PROBE_MAX_TOKENS,
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json",
    }

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        return _fail(
            settings,
            LlmErrorClass.TIMEOUT,
            "连接超时：网络不通，或该地址在你所在网络不可达。"
            + ERROR_HINTS_ZH.get(LlmErrorClass.TIMEOUT.value, ""),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    except httpx.HTTPError as exc:
        return _fail(
            settings,
            LlmErrorClass.TIMEOUT,
            f"无法连接到 {settings.base_url}（{type(exc).__name__}）。请检查网络或把地址改成网关地址。",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    latency = int((time.perf_counter() - started) * 1000)
    status = resp.status_code

    if status == 200:
        try:
            data = resp.json()
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        except Exception:  # noqa: BLE001 - 返回体不是 JSON 也说明"能连通但不对"
            content = ""
        if not content:
            return _fail(
                settings,
                LlmErrorClass.EMPTY_RESPONSE,
                "连通了，但返回内容为空（可能模型名不对，或该模型不支持此接口）。",
                http_status=status,
                latency_ms=latency,
            )
        return ProbeResult(
            ok=True,
            mode="live",
            message_zh=f"连接成功：{settings.model} 在 {latency} ms 内正常返回。",
            latency_ms=latency,
            http_status=status,
        )

    if status in (401, 403):
        return _fail(
            settings,
            LlmErrorClass.AUTH,
            f"密钥无效或无权限（HTTP {status}）。请到模型控制台确认密钥是否可用、是否欠费。",
            http_status=status,
            latency_ms=latency,
        )
    if status == 429:
        return _fail(
            settings,
            LlmErrorClass.RATE_LIMIT,
            f"被限流或额度用尽（HTTP 429）。等一会儿再试，或换一个密钥。",
            http_status=status,
            latency_ms=latency,
        )
    if status == 404:
        return _fail(
            settings,
            LlmErrorClass.UNKNOWN,
            f"地址或模型名不对（HTTP 404）：{settings.base_url} / {settings.model}。",
            http_status=status,
            latency_ms=latency,
        )
    if 400 <= status < 500:
        return _fail(
            settings,
            LlmErrorClass.UNKNOWN,
            f"请求被拒绝（HTTP {status}）：多为模型名不存在或参数不被接受。",
            http_status=status,
            latency_ms=latency,
        )
    return _fail(
        settings,
        LlmErrorClass.UNKNOWN,
        f"服务端返回 {status}，稍后重试；若持续出现请更换地址。",
        http_status=status,
        latency_ms=latency,
    )
