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
from config.providers import (
    ProviderProfile,
    auth_headers,
    detect_provider,
    get_provider,
    normalize_base_url,
    parse_extra_headers,
    profile_of,
)
from config.settings import Settings
from core.enums import ERROR_HINTS_ZH, LlmErrorClass
from services import net_audit
from services.compat import diagnose_error, error_class, extract_message

__all__ = [
    "LOCAL_DEFAULT_BASE_URL",
    "LOCAL_DEFAULT_MODELS",
    "LocalEngineProbe",
    "ProbeResult",
    "engine_root",
    "list_models",
    "mask_key",
    "probe_connection",
    "probe_local_engine",
]

PROBE_TIMEOUT_S = 10.0
PROBE_MAX_TOKENS = 8

# 本机推理引擎（Ollama）的默认入口与常用模型名。放在这里而不是 UI 里，
# 是因为「探测引擎」属于连接自检的一部分，与「探测服务商」共用同一套文案规范。
LOCAL_DEFAULT_BASE_URL = "http://127.0.0.1:11434/v1"
LOCAL_DEFAULT_MODELS = ("qwen3-8b-local", "qwen3:8b", "qwen3:4b")
LOCAL_PROBE_TIMEOUT_S = 2.5


@dataclass(frozen=True, slots=True)
class LocalEngineProbe:
    """本机推理引擎的探测结果。

    与 `ProbeResult` 分开：那一个是"密钥能不能用"，这一个是"本机有没有装、装了什么"，
    两者失败时该说的话完全不同（前者要人去控制台，后者要人去双击一个 `.bat`）。
    """

    running: bool
    engine_root: str
    models: tuple[str, ...] = ()
    message_zh: str = ""
    latency_ms: int = 0
    error_class: str | None = None


def engine_root(base_url: str) -> str:
    """把 OpenAI 兼容地址还原成引擎根地址：`…:11434/v1` → `…:11434`。

    探的是引擎自己的 `/api/tags`（Ollama 的模型清单），不是 OpenAI 的 `/v1/models`；
    写完 base_url 的人只记得带 `/v1` 的那一串，所以这里替他去掉。
    """
    root = (base_url or "").strip().rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return root


def probe_local_engine(
    base_url: str = LOCAL_DEFAULT_BASE_URL,
    *,
    timeout_s: float = LOCAL_PROBE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> LocalEngineProbe:
    """问一次本机引擎"你在不在、装了哪些模型"。

    刻意不做重试：没启动的引擎 2 秒内就该给答案，晚了反而让人以为界面卡住。
    `transport` 只为测试注入。
    """
    root = engine_root(base_url)
    if not root:
        return LocalEngineProbe(
            running=False,
            engine_root="",
            message_zh="接口地址是空的：先填 http://127.0.0.1:11434/v1。",
        )
    url = root + "/api/tags"
    started = time.perf_counter()
    net_audit.check(url, "本机引擎探测")
    net_audit.record("llm", url, note="本机引擎探测")
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.get(url)
    except httpx.TimeoutException:
        return LocalEngineProbe(
            running=False,
            engine_root=root,
            message_zh=(
                "本机模型服务没有响应：要么没启动，要么地址不对。"
                "先在命令行跑 `ollama serve`（或启动你的本地推理服务），再点一次检测。"
            ),
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_class=LlmErrorClass.TIMEOUT.value,
        )
    except httpx.HTTPError as exc:
        return LocalEngineProbe(
            running=False,
            engine_root=root,
            message_zh=(
                f"连不上 {root}（{type(exc).__name__}）。"
                "还没装的话先装 Ollama，装好后它会常驻在本机 11434 端口。"
            ),
            latency_ms=int((time.perf_counter() - started) * 1000),
            error_class=LlmErrorClass.TIMEOUT.value,
        )

    latency = int((time.perf_counter() - started) * 1000)
    if resp.status_code != 200:
        return LocalEngineProbe(
            running=False,
            engine_root=root,
            message_zh=f"{root} 端口能通，但返回 HTTP {resp.status_code}：这多半不是 Ollama。",
            latency_ms=latency,
            error_class=LlmErrorClass.UNKNOWN.value,
        )

    try:
        payload = resp.json()
    except ValueError:
        return LocalEngineProbe(
            running=False,
            engine_root=root,
            message_zh=f"{root} 返回的不是 JSON：这个地址上跑的不是 Ollama。",
            latency_ms=latency,
            error_class=LlmErrorClass.UNKNOWN.value,
        )

    names: list[str] = []
    items = payload.get("models") if isinstance(payload, dict) else None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            value = item.get("name") or item.get("model")
            if isinstance(value, str) and value.strip():
                names.append(value.strip())
    seen: set[str] = set()
    unique = tuple(x for x in names if not (x in seen or seen.add(x)))

    if not unique:
        return LocalEngineProbe(
            running=True,
            engine_root=root,
            models=(),
            message_zh=(
                "引擎跑起来了，但还没有模型：先在命令行执行 `ollama pull qwen3:8b` 拉一个模型，"
                "或用 `ollama create` 导入本地 GGUF 文件（断网也能导入）。"
            ),
            latency_ms=latency,
        )
    return LocalEngineProbe(
        running=True,
        engine_root=root,
        models=unique,
        message_zh=f"本机引擎在跑：已装 {len(unique)} 个模型（{'、'.join(unique[:4])}）。",
        latency_ms=latency,
    )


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
    settings: Settings, klass: LlmErrorClass, message: str, *, http_status: int | None = None,
    latency_ms: int = 0,
) -> ProbeResult:
    return ProbeResult(
        ok=False,
        mode=settings.effective_mode,
        message_zh=redact(message, settings.api_key),
        latency_ms=latency_ms,
        error_class=klass.value,
        http_status=http_status,
    )


def _endpoint(settings: Settings) -> tuple[str, ProviderProfile, dict[str, str]]:
    """把 Settings 解析成 `(规范化地址, 服务商档案, 认证头)`。

    自检、拉清单、读图三处都要这套判断，集中一份避免各写一遍而漂移。
    密钥只出现在返回的 headers 里，不参与任何文案拼接。
    """
    base = normalize_base_url(settings.base_url, provider_key=settings.llm_provider)
    declared = get_provider(settings.llm_provider)
    if declared is not None and declared.key != "auto":
        profile = declared
    else:
        profile = profile_of(detect_provider(base))
    headers = auth_headers(
        profile,
        settings.api_key,
        style_override=settings.llm_auth_style,
        extra=parse_extra_headers(settings.llm_extra_headers),
    )
    return base, profile, headers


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

    base, _profile, headers = _endpoint(settings)
    url = base.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.model,
        "messages": [{"role": "user", "content": "回复 OK 两个字母即可"}],
        "max_tokens": PROBE_MAX_TOKENS,
        "stream": False,
    }

    started = time.perf_counter()
    # 探测也是一次真实的出网请求：不经过守卫的话，勾着「完全本机」点"测试连接"，
    # 请求照样带着真实密钥发出去，审计面板还显示 0 次外发。
    net_audit.check(url, "模型测试")
    net_audit.record("llm", url, note="连接测试")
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
            # 统一解析：正文可能在 content，也可能只在 reasoning_content。
            content = extract_message(resp.json()).text
        except ValueError:  # 返回体不是 JSON 也说明"能连通但不对"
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

    if status == 404:
        # 404 单独说清"地址 / 模型名"两个嫌疑人，比通用诊断更有指向性。
        return _fail(
            settings,
            LlmErrorClass.UNKNOWN,
            f"地址或模型名不对（HTTP 404）：{base} / {settings.model}。",
            http_status=status,
            latency_ms=latency,
        )
    # 其余交给统一诊断：余额不足、模型未开通、参数不支持这些都写在错误体里，
    # 只看状态码会把它们统统说成"请求被拒绝"。
    diag = diagnose_error(status, resp.text, model=settings.model)
    return _fail(
        settings,
        error_class(diag.kind),
        diag.hint_zh,
        http_status=status,
        latency_ms=latency,
    )


def list_models(
    settings: Settings,
    *,
    timeout_s: float = PROBE_TIMEOUT_S,
    transport: httpx.BaseTransport | None = None,
) -> tuple[list[str], str]:
    """拉取服务商的模型清单（`GET {base_url}/models`）。

    为什么必须"拉"而不是写死：模型 id 由服务商决定，本项目不能假设
    `deepseek-chat` 之外还有谁、叫什么名（视觉模型尤其如此）。
    面板把这份清单做成下拉，用户就能直接切换；拉不到时退回手填。

    返回 `(模型 id 列表, 说明)`。说明为空表示成功；非空是给人看的中文原因。
    这里**故意不抛异常**：拉清单失败不该阻断使用，手填仍可用。
    """
    if not settings.api_key:
        return [], "还没有密钥：填入后可以拉取模型列表；也可以直接手填模型名。"
    base, _profile, headers = _endpoint(settings)
    url = base.rstrip("/") + "/models"
    # 这里同样会带着密钥出网；守卫必须先问过，否则「完全本机」只是一句话。
    net_audit.check(url, "模型清单")
    net_audit.record("llm", url, note="拉取模型列表")
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.get(url, headers=headers)
    except httpx.TimeoutException:
        return [], "拉取模型列表超时；可以直接手填模型名。"
    except httpx.HTTPError as exc:
        return [], f"拉取模型列表失败（{type(exc).__name__}）；可以直接手填模型名。"

    if resp.status_code != 200:
        hint = "该服务不提供 /models 接口" if resp.status_code == 404 else f"HTTP {resp.status_code}"
        return [], f"拉取模型列表失败（{hint}）；可以直接手填模型名。"

    try:
        payload = resp.json()
    except ValueError:
        return [], "模型列表不是合法 JSON；可以直接手填模型名。"

    # 形状不一：OpenAI 是 {"data":[...]}，vLLM/KServe 网关常见 {"items":[...]}，
    # 也有直接给数组或 {"models":[...]} 的。都认，别让"刷新模型"在这种网关上失灵。
    items: object = None
    if isinstance(payload, dict):
        for key in ("data", "items", "models"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    else:
        items = payload
    if not isinstance(items, list):
        return [], "模型列表格式不认识（既不是 data 也不是 items 数组）；可以直接手填模型名。"

    ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            ids.append(item)
        elif isinstance(item, dict):
            # `id` 可能不是字符串：有的网关给自增整数（1、2…），真正的模型名在 name 里。
            # 先取字符串 id，取不到再退回 name——否则整份清单会被当成"空的"。
            value = item.get("id")
            if not isinstance(value, str) or not value.strip():
                value = item.get("name")
            if isinstance(value, str) and value.strip():
                ids.append(value.strip())
    # 去重但保留服务商给的顺序（通常新模型在前）。
    seen: set[str] = set()
    unique = [x for x in ids if not (x in seen or seen.add(x))]
    if not unique:
        return [], "模型列表是空的；可以直接手填模型名。"
    return unique, ""

