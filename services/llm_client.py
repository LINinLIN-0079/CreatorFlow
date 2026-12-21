"""LLM 客户端（01 §8）：live / mock / replay 三模式，同一套对外的调用形状。

三条判断都体现在代码里：
1. **没有 key 也能跑**：`effective_mode` 在 live 缺 key 时降级为 mock，
   而且降级原因要写进 `prompt_run`，不能假装"其实调通了"。
2. **可重试的才重试**：只有 TIMEOUT / RATE_LIMIT / EMPTY_RESPONSE 走指数退避；
   结构错误（INVALID_JSON / SCHEMA_MISMATCH）走"修复重试"，最多 2 次。
3. **密钥不进日志、不进库、不进夹具**：请求体只落白名单字段，响应过 `redact()`。
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Sequence

import httpx
from pydantic import BaseModel, ValidationError

from config.logging_conf import get_logger, redact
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
from core.enums import (
    LlmErrorClass,
    RETRYABLE_ERRORS,
    Stage,
)
from core.prompts import DEFAULT_REGISTRY, STAGE_BY_MODULE, Message, PromptRegistry
from services import mock_llm, net_audit
from services.compat import AdaptAction, diagnose_error, error_class, extract_message

log = get_logger(__name__)

# 总尝试次数上界：与 settings._RANGES 的 max_attempts 区间、schema.sql 的 attempt CHECK 同为 1..5，
# 配置填多少就真的跑多少轮（此前写死 3，导致配置填 4/5 无效）。
MAX_TOTAL_ATTEMPTS_CEILING = 5
MAX_REPAIR_ATTEMPTS = 2  # 内容/格式类修复重试的上限：最多 2 次
MAX_TRANSIENT_RETRIES = 2  # 网络超时 / 限流 / 空响应：有限重试 + 指数退避
# 截断时最多自动放宽两次上限：2000 → 4000 → 8000
MAX_TRUNCATION_ESCALATIONS = 2
MAX_TOKENS_CEILING = 8000
# 参数适配：一次调用内最多为"服务商不认这个参数"改几轮请求。
# 3 轮足够覆盖 json_schema→json_object→不发、temperature→不发、max_tokens 减半→不发
# 这条链；再多就是在替一个根本用不了的配置瞎试。
MAX_PARAM_ADAPTATIONS = 3

# 失败分类（决定"谁来修"）：
#   FORMAT_ERRORS      —— 模型自己能改：JSON 不合法、字段/形状不符、内容不达标
#   TRANSIENT_ERRORS   —— 等一等可能就好：超时、限流、空响应（有限重试 + 退避）
#   CONFIG_ERRORS      —— 只能人去改：缺密钥、鉴权失败；重试没有任何意义
FORMAT_ERRORS = frozenset({LlmErrorClass.INVALID_JSON, LlmErrorClass.SCHEMA_MISMATCH})
TRANSIENT_ERRORS = frozenset(RETRYABLE_ERRORS)
CONFIG_ERRORS = frozenset({LlmErrorClass.CONFIG_MISSING, LlmErrorClass.AUTH})
BACKOFF_CAP_S = 30.0  # 与设置页 backoff_base_s 的 0–30 区间对齐；以前钉死 8 秒，配置调大后也不生效
RESPONSE_TEXT_LIMIT = 2000


@dataclass(frozen=True, slots=True)
class LlmAttempt:
    number: int
    status: str  # ok / failed
    error_class: LlmErrorClass | None
    latency_ms: int
    response_text: str = ""
    http_status: int | None = None


@dataclass(frozen=True, slots=True)
class LlmResult:
    module: str
    stage: Stage
    prompt_version: str
    prompt_sha256: str
    model_name: str
    mode: str
    request_hash: str
    idempotency_key: str
    text: str
    data: BaseModel
    attempts: tuple[LlmAttempt, ...]
    elapsed_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    # 可观测性：首次失败的类型 + 一共自动重试了几次（含网络重试与修复重试）
    first_error_class: LlmErrorClass | None = None
    retry_count: int = 0

    @property
    def last_attempt(self) -> LlmAttempt:
        return self.attempts[-1]

    @property
    def meta(self) -> LlmRunMeta:
        return LlmRunMeta(
            module=self.module,
            stage=self.stage,
            prompt_version=self.prompt_version,
            prompt_sha256=self.prompt_sha256,
            model_name=self.model_name,
            mode=self.mode,
            request_hash=self.request_hash,
            idempotency_key=self.idempotency_key,
        )


@dataclass(frozen=True, slots=True)
class LlmRunMeta:
    """一次生成请求的"身份"：失败时也要能落到 prompt_run 里，所以单独带出来。"""

    module: str
    stage: Stage
    prompt_version: str
    prompt_sha256: str
    model_name: str
    mode: str
    request_hash: str
    idempotency_key: str


class LlmError(RuntimeError):
    """对 UI 友好：`message_zh` 直接可展示，`error_class` 用于落库与单测断言。"""

    def __init__(
        self,
        error_class: LlmErrorClass,
        message_zh: str,
        *,
        attempts: Sequence[LlmAttempt] = (),
        http_status: int | None = None,
        detail: str = "",
        meta: LlmRunMeta | None = None,
    ) -> None:
        super().__init__(f"[{error_class}] {message_zh}")
        self.error_class = error_class
        self.message_zh = message_zh
        self.attempts = tuple(attempts)
        self.http_status = http_status
        self.detail = detail
        self.meta = meta
        self.retryable = error_class in RETRYABLE_ERRORS


@dataclass(slots=True)
class _CallResult:
    text: str
    http_status: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    request_payload: dict[str, Any] = field(default_factory=dict)
    # 服务端明确说"被 max_tokens 截断"时置真：这类失败重问同一句没用，
    # 得先把上限调大（12 镜分镜脚本很容易超过 2000 token）。
    truncated: bool = False
    # 正文取自 reasoning_content（推理模型只给思考、不给 content）。
    # 不是错误，但值得记一笔：说明这个模型的输出习惯与 `response_format` 不吻合。
    used_reasoning: bool = False


class _BackendError(Exception):
    def __init__(
        self,
        error_class: LlmErrorClass,
        message_zh: str,
        *,
        http_status: int | None = None,
        detail: str = "",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message_zh)
        self.error_class = error_class
        self.message_zh = message_zh
        self.http_status = http_status
        self.detail = detail
        # 服务端在 429/503 里给了 Retry-After 就按它等：自己算的指数退避
        # 和服务商"请 30 秒后再试"常常差一个数量级，抢跑只会再吃一次限流。
        self.retry_after = retry_after


def _parse_base_url(url: str) -> bool:
    """地址必须是带 http(s) scheme 与 host 的绝对 URL。

    只做"能不能发出去"的判断，不检查可达性：可达性交给 httpx 与重试逻辑。
    写成 `api.deepseek.com/v1` 这类相对路径时，httpx 会在很晚的地方抛
    UnsupportedProtocol 或 urllib 的 ValueError，最终被误诊成"网络不可用"。
    """
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, ValueError):
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.host)


_STAGE_BY_MODULE: dict[str, Stage] = {module: Stage(stage) for module, stage in STAGE_BY_MODULE.items()}


def _retry_after_seconds(response: httpx.Response) -> float | None:
    """读 Retry-After：允许秒数与 HTTP 日期两种写法，读不懂就当没给。"""
    raw = (response.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


_SCHEMA_KEEP = {
    "type", "properties", "required", "items", "enum", "const",
    "anyOf", "oneOf", "allOf", "description", "minimum", "maximum",
    "minLength", "maxLength", "minItems", "maxItems", "pattern",
    # 契约里的 extra="forbid" 会生成 additionalProperties: false。
    # 不保留它，模型就能随手塞契约外的字段，直到 pydantic 校验才失败——
    # 等于把"格式约束"从服务端挪到了本地重试里。
    "additionalProperties",
}


def _strip_schema(schema: dict[str, Any], _root: dict[str, Any] | None = None) -> dict[str, Any]:
    """把 pydantic 的 schema 压成结构化输出服务端能吃的最小形状。

    pydantic 会带 title / default / examples / defs / ref 这些东西，
    小模型约束解码的转换器对它们并不都认（Ollama 走的是 llama.cpp 的
    json-schema 到 grammar 的转换）。这里只留类型与结构信息，并把 ref
    就地展开，让服务端拿到一张自包含的 schema。
    """
    root = _root if _root is not None else schema
    if not isinstance(schema, dict):
        return schema

    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: Any = root
        for part in ref[2:].split("/"):
            if not isinstance(target, dict):
                break
            target = target.get(part)
        if isinstance(target, dict):
            return _strip_schema(target, root)

    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _SCHEMA_KEEP:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: _strip_schema(sub, root) for name, sub in value.items()}
        elif key == "items" and isinstance(value, (dict, list)):
            if isinstance(value, list):
                out[key] = [_strip_schema(item, root) for item in value]
            else:
                out[key] = _strip_schema(value, root)
        elif key in ("anyOf", "oneOf", "allOf") and isinstance(value, list):
            out[key] = [_strip_schema(item, root) for item in value]
        else:
            out[key] = value

    if out.get("type") == "object" and "properties" in out and "required" not in out:
        out["required"] = list(out["properties"].keys())
    return out


def _apply_no_think(messages: list[Message]) -> list[Message]:
    """给最后一条 user 消息前置 `/no_think`。

    为什么需要：Qwen3 这类混合思考模型默认先"想"再答，开着思考去要
    `response_format=json_object` 时会只产出思考过程、`content` 变成空串，
    上层看到的就是"模型返回空内容"。本机实测：同一模型，不加 /no_think 时
    JSON 服从 0/3，加了之后 3/3、8k 上下文正常、26.8 tok/s。

    为什么动 user 而不是 system：system 里写着"只输出 JSON"这类硬约束，
    改它风险更大；`/no_think` 是 Qwen3 的软开关，出现在任一消息里都生效。
    """
    patched = [dict(message) for message in messages]
    for message in reversed(patched):
        if message.get("role") == "user":
            content = str(message.get("content") or "")
            if "/no_think" not in content:
                message["content"] = f"/no_think\n{content}"
            return patched
    return patched


# 通义 / 混元 / DeepSeek 都要求"用了 json_object，提示词里就必须出现 json 字样"，
# 否则 400。这条提示只在确实缺关键词时才追加（幂等），不会污染本来就合规的提示词。
_JSON_KEYWORD_HINT = (
    "【输出格式】本次回复必须是 JSON：只输出一个 JSON 对象，"
    "不要解释文字、不要 Markdown 代码块。"
)


def _apply_json_keyword(messages: list[Message]) -> list[Message]:
    """确保 messages 里至少有一处出现「json」字样。

    优先加在 system（那是格式约束该待的地方，权重高）；没有 system 才退到
    最后一条 user。已经是 json 敏感的服务商就原样返回，不重复追加。
    """
    patched = [dict(message) for message in messages]

    def needs(content: str) -> bool:
        return "json" not in content.lower()

    for message in patched:
        if message.get("role") == "system":
            content = str(message.get("content") or "")
            if needs(content):
                message["content"] = f"{content}\n{_JSON_KEYWORD_HINT}" if content else _JSON_KEYWORD_HINT
            return patched
    for message in reversed(patched):
        if message.get("role") == "user":
            content = str(message.get("content") or "")
            if needs(content):
                message["content"] = f"{content}\n{_JSON_KEYWORD_HINT}" if content else _JSON_KEYWORD_HINT
            return patched
    return patched


# 请求体里"可选参数"的当前状态。一次调用内可被服务商的 4xx 逐步降级。
# 用不可变对象而不是可变 dict：每次降级产生新值，`caps != caps` 就能判断
# "这一步能不能降"，不必另外维护一个"已试过哪些参数"的集合。
@dataclass(frozen=True, slots=True)
class _RequestCaps:
    # "" | "json_object" | "json_schema"。降级顺序是 json_schema → json_object → 不发。
    response_format: str = ""
    temperature: bool = True
    # 1.0 = 用配置值；0.5 = 减半；0.0 = 干脆不发（服务端有默认值）。
    max_tokens_scale: float = 1.0
    # 是否已确认"提示词里必须有 json 字样"
    json_keyword: bool = False

    def without(self, action: AdaptAction) -> "_RequestCaps":
        """按诊断结果退让一步；退无可退时原样返回（调用方据此停止重试）。"""
        if action == "response_format":
            if self.response_format == "json_schema":
                # 先降一级：很多服务商支持 json_object 但不支持 json_schema，
                # 一步退回"完全不发"会白白丢掉结构化输出。
                return replace(self, response_format="json_object")
            if self.response_format == "json_object":
                return replace(self, response_format="")
            return self
        if action == "json_keyword":
            return self if self.json_keyword else replace(self, json_keyword=True)
        if action == "temperature":
            return replace(self, temperature=False) if self.temperature else self
        if action == "max_tokens":
            if self.max_tokens_scale <= 0:
                return self
            return replace(
                self, max_tokens_scale=0.0 if self.max_tokens_scale <= 0.5 else 0.5
            )
        return self


class LLMClient:
    def __init__(
        self,
        settings: Settings,
        *,
        registry: PromptRegistry | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] | None = None,
        rng: random.Random | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings
        self.registry = registry or DEFAULT_REGISTRY
        self._transport = transport
        self._sleep = sleep or time.sleep
        self._rng = rng or random.Random()
        self._clock = clock or time.perf_counter

    # ── 对外入口 ─────────────────────────────────────────────
    def generate_json(
        self,
        module: str,
        *,
        out_model: type[BaseModel],
        idempotency_key: str,
        extra: dict[str, str] | None = None,
        check: Callable[[object], None] | None = None,
    ) -> LlmResult:
        mode = self.settings.effective_mode
        messages = self.registry.render(module, extra=extra)
        prompt_version = self.registry.version(module)
        prompt_sha256 = self.registry.fingerprint(module)
        # 注意：哈希只由"影响输出的输入"决定，**不含 mode**——否则 live 录下的
        # 带子（mode=live）在 replay 下算出的键不同，永远命不中（F-02）。
        request_hash = self._request_hash(prompt_version, messages)

        meta = LlmRunMeta(
            module=module,
            stage=_STAGE_BY_MODULE[module],
            prompt_version=prompt_version,
            prompt_sha256=prompt_sha256,
            model_name=self.settings.model,
            mode=mode,
            request_hash=request_hash,
            idempotency_key=idempotency_key,
        )

        started = self._clock()
        attempts: list[LlmAttempt] = []
        first_error_class: LlmErrorClass | None = None
        retry_count = 0
        retries_left = min(MAX_TRANSIENT_RETRIES, max(1, self.settings.max_attempts) - 1)
        repairs_left = MAX_REPAIR_ATTEMPTS
        # 输出被 max_tokens 截断时可以自动放宽上限重问（不解 JSON、不占用修复预算）：
        # 一条长消息能抽出几十个实体，很容易超过 2000 token，截断则 JSON 必然是不完整的。
        escalate_left = MAX_TRUNCATION_ESCALATIONS
        call_max_tokens: int | None = None
        working_messages = list(messages)
        last_error: LlmError | None = None
        total_attempts = min(MAX_TOTAL_ATTEMPTS_CEILING, max(1, self.settings.max_attempts))

        for number in range(1, total_attempts + 1):
            attempt_started = self._clock()
            try:
                call = self._call(
                    mode,
                    module=module,
                    schema=out_model.model_json_schema() if self.settings.json_schema else None,
                    messages=working_messages,
                    request_hash=request_hash,
                    extra=extra,
                    max_tokens=call_max_tokens,
                )
            except _BackendError as exc:
                latency = int((self._clock() - attempt_started) * 1000)
                attempts.append(
                    LlmAttempt(
                        number=number,
                        status="failed",
                        error_class=exc.error_class,
                        latency_ms=latency,
                        http_status=exc.http_status,
                    )
                )
                first_error_class = first_error_class or exc.error_class
                last_error = LlmError(
                    exc.error_class,
                    exc.message_zh,
                    attempts=attempts,
                    http_status=exc.http_status,
                    detail=exc.detail,
                    meta=meta,
                )
                if exc.error_class in CONFIG_ERRORS:
                    # 缺密钥 / 鉴权失败：重试和"让模型改"都不会有用，直接报配置问题。
                    self._log_outcome(module, ok=False, first_error=first_error_class,
                                      retries=retry_count, attempts=attempts, started=started)
                    log.error("llm config-error module=%s error=%s", module, exc.error_class)
                    raise LlmError(
                        exc.error_class,
                        f"{exc.message_zh}（这是配置问题：把密钥/权限改好再点一次，重新生成没有意义）",
                        attempts=attempts,
                        http_status=exc.http_status,
                        detail=exc.detail,
                        meta=meta,
                    ) from exc
                if exc.error_class in TRANSIENT_ERRORS and retries_left > 0:
                    retries_left -= 1
                    retry_count += 1
                    self._sleep(self._backoff(number, retry_after=exc.retry_after))
                    log.warning(
                        "llm retry module=%s attempt=%s error=%s detail=%s",
                        module,
                        number,
                        exc.error_class,
                        exc.detail,
                    )
                    continue
                self._log_outcome(module, ok=False, first_error=first_error_class,
                                  retries=retry_count, attempts=attempts, started=started)
                raise last_error from exc

            text = call.text.strip()
            # 先说截断、再说空内容：被 max_tokens 截断时正文完全可能是空的，
            # 先抛空响应就把"放宽上限重问"这条路彻底堵死了（以前就是这个顺序）。
            if not text and not call.truncated:
                latency = int((self._clock() - attempt_started) * 1000)
                attempts.append(
                    LlmAttempt(
                        number=number,
                        status="failed",
                        error_class=LlmErrorClass.EMPTY_RESPONSE,
                        latency_ms=latency,
                        http_status=call.http_status,
                    )
                )
                last_error = LlmError(
                    LlmErrorClass.EMPTY_RESPONSE,
                    "模型返回空内容",
                    attempts=attempts,
                    http_status=call.http_status,
                    meta=meta,
                )
                first_error_class = first_error_class or LlmErrorClass.EMPTY_RESPONSE
                if retries_left > 0:
                    retries_left -= 1
                    retry_count += 1
                    self._sleep(self._backoff(number))
                    continue
                self._log_outcome(module, ok=False, first_error=first_error_class,
                                  retries=retry_count, attempts=attempts, started=started)
                raise last_error

            # 先判"是不是 JSON"，再判"是不是我们要的形状"：两种失败的处置完全不同
            # （前者重问一次通常就好，后者要带着错误信息做修复重试）。
            shape_error: Exception | None = None
            error_class: LlmErrorClass | None = None
            data: BaseModel | None = None

            used_tokens = call_max_tokens or self.settings.max_tokens
            if call.truncated and escalate_left > 0 and used_tokens < MAX_TOKENS_CEILING:
                # finish_reason == "length"：服务端明确说被截断了。
                # 这时候重问同一句、或把残句当"修复"喂回去都是浪费一次机会，
                # 正确做法是把上限翻倍再来一次。
                # 已经顶到 8000 时不再"放宽"（那是原地重试），落到下面的失败分支说清原因。
                escalate_left -= 1
                first_error_class = first_error_class or LlmErrorClass.INVALID_JSON
                retry_count += 1
                used = used_tokens
                call_max_tokens = min(used * 2, MAX_TOKENS_CEILING)
                latency = int((self._clock() - attempt_started) * 1000)
                attempts.append(
                    LlmAttempt(
                        number=number,
                        status="failed",
                        error_class=LlmErrorClass.INVALID_JSON,
                        latency_ms=latency,
                        response_text=self._safe_text(text),
                        http_status=call.http_status,
                    )
                )
                log.warning(
                    "llm truncated module=%s attempt=%s max_tokens %s -> %s",
                    module,
                    number,
                    used,
                    call_max_tokens,
                )
                last_error = LlmError(
                    LlmErrorClass.INVALID_JSON,
                    f"输出被长度上限截断（max_tokens={used}），已自动放宽到 {call_max_tokens} 重试",
                    attempts=attempts,
                    http_status=call.http_status,
                    meta=meta,
                )
                continue

            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                error_class = LlmErrorClass.INVALID_JSON
                shape_error = exc
            else:
                try:
                    data = out_model.model_validate(payload)
                except ValidationError as exc:
                    error_class = LlmErrorClass.SCHEMA_MISMATCH
                    shape_error = exc
                else:
                    # 业务侧的"够不够详尽"也走修复重试：模型给一句"这条视频讲清了四件事"
                    # 时字段是合规的，但内容等于没写——只有把它当失败重问一次，才算真拦住。
                    if check is not None:
                        try:
                            check(data)
                        except (ValueError, KeyError, TypeError) as exc:
                            # F-13：业务校验器里常见的是 data["claims"] 这种取值，
                            # 抛出来的是 KeyError；旧实现只接 ValueError，于是直接
                            # 冒泡成原始 Python 报错、绕过修复重试。这里统一当"可修复
                            # 的格式/内容失败"处理：带原因重问，最终仍由 LlmError 收口。
                            error_class = LlmErrorClass.SCHEMA_MISMATCH
                            shape_error = exc
                            data = None

            if error_class is not None or data is None:
                assert shape_error is not None and error_class is not None
                exc = shape_error
                thin = isinstance(exc, ValueError) and not isinstance(
                    exc, (ValidationError, json.JSONDecodeError)
                )
                latency = int((self._clock() - attempt_started) * 1000)
                attempts.append(
                    LlmAttempt(
                        number=number,
                        status="failed",
                        error_class=error_class,
                        latency_ms=latency,
                        response_text=self._safe_text(text),
                        http_status=call.http_status,
                    )
                )
                last_error = LlmError(
                    error_class,
                    (
                        ("模型这次写得太单薄（%s），正在重写" % str(exc)[:60])
                        if thin and repairs_left
                        else ("模型这次写得太单薄（%s），重写后仍不达标" % str(exc)[:60])
                        if thin
                        else (
                            (
                                f"输出被长度上限截断（max_tokens={call_max_tokens or self.settings.max_tokens}）："
                                "已经到 8000 上限，调大没用了——缩短要求，或把内容拆成两版再生成"
                            )
                            if call.truncated and (call_max_tokens or self.settings.max_tokens) >= MAX_TOKENS_CEILING
                            else (
                                "输出被长度上限截断（max_tokens=%s）：把 CREATORFLOW_LLM_MAX_TOKENS 调大后重试"
                                % (call_max_tokens or self.settings.max_tokens)
                                if call.truncated
                                else ("模型输出格式异常，正在尝试修复" if repairs_left else "模型输出格式异常，已重试修复仍失败")
                            )
                        )
                    ),
                    attempts=attempts,
                    http_status=call.http_status,
                    detail=str(exc)[:500],
                    meta=meta,
                )
                first_error_class = first_error_class or error_class
                if repairs_left > 0:
                    repairs_left -= 1
                    retry_count += 1
                    working_messages = self._repair_messages(
                        messages,
                        text,
                        exc,
                        error_class=error_class,
                        attempt=retry_count,
                        limit=MAX_REPAIR_ATTEMPTS,
                        thin=thin,
                    )
                    log.warning("llm repair module=%s attempt=%s error=%s", module, number, error_class)
                    continue
                self._dump_debug(module, text, str(exc))
                self._log_outcome(module, ok=False, first_error=first_error_class,
                                  retries=retry_count, attempts=attempts, started=started)
                raise last_error from exc

            latency = int((self._clock() - attempt_started) * 1000)
            attempts.append(
                LlmAttempt(
                    number=number,
                    status="ok",
                    error_class=None,
                    latency_ms=latency,
                    response_text=self._safe_text(text),
                    http_status=call.http_status,
                )
            )
            self._log_outcome(
                module,
                ok=True,
                first_error=first_error_class,
                retries=retry_count,
                attempts=attempts,
                started=started,
            )
            return LlmResult(
                module=module,
                stage=_STAGE_BY_MODULE[module],
                prompt_version=prompt_version,
                prompt_sha256=prompt_sha256,
                model_name=self.settings.model,
                mode=mode,
                request_hash=request_hash,
                idempotency_key=idempotency_key,
                text=text,
                data=data,
                attempts=tuple(attempts),
                elapsed_ms=int((self._clock() - started) * 1000),
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                first_error_class=first_error_class,
                retry_count=retry_count,
            )

        raise last_error or LlmError(LlmErrorClass.UNKNOWN, "未知错误", meta=meta)

    # ── 三种模式 ─────────────────────────────────────────────
    def _call(
        self,
        mode: str,
        *,
        module: str,
        schema: dict[str, Any] | None = None,
        messages: list[Message],
        request_hash: str,
        extra: dict[str, str] | None = None,
        max_tokens: int | None = None,
    ) -> _CallResult:
        if mode == "live":
            return self._call_live(
                messages, request_hash=request_hash, max_tokens=max_tokens, schema=schema
            )
        if mode == "replay":
            return self._call_replay(request_hash)
        return self._call_mock(module, extra=extra)

    def _call_mock(
        self,
        module: str,
        *,
        extra: dict[str, str] | None = None,
    ) -> _CallResult:
        fixture = self._fixture_path(module)
        if fixture.is_file():
            try:
                payload = json.loads(fixture.read_text(encoding="utf-8"))
                return _CallResult(text=str(payload["response"]["content"]))
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise _BackendError(
                    LlmErrorClass.UNKNOWN,
                    f"离线夹具 {fixture.name} 已损坏",
                    detail=str(exc),
                ) from exc
        data = mock_llm.synthesize(module, extra=extra)
        return _CallResult(text=data.model_dump_json())

    def _call_replay(self, request_hash: str) -> _CallResult:
        path = self.settings.cassette_dir / f"{request_hash}.json"
        if not path.is_file():
            raise _BackendError(
                LlmErrorClass.CONFIG_MISSING,
                "缺少离线录制数据（replay 未命中）：请先用 CREATORFLOW_LLM_MODE=live 与 "
                "CREATORFLOW_LLM_CASSETTE_MODE=record 把同样的项目/资料/提示词版本跑一次录制，"
                "再切回 replay；或直接改用 mock 离线演示模式",
                detail=f"未找到夹具 {path}",
            )
        payload = json.loads(path.read_text(encoding="utf-8"))
        try:
            return _CallResult(text=str(payload["response"]["content"]))
        except (KeyError, TypeError) as exc:
            raise _BackendError(
                LlmErrorClass.CONFIG_MISSING, f"离线录制文件 {path.name} 结构不完整", detail=str(exc)
            ) from exc

    def _call_live(
        self,
        messages: list[Message],
        *,
        request_hash: str,
        max_tokens: int | None = None,
        schema: dict[str, Any] | None = None,
    ) -> _CallResult:
        if not self.settings.api_key:
            raise _BackendError(
                LlmErrorClass.CONFIG_MISSING, "未配置模型密钥，已切换离线演示模式"
            )
        profile = self._profile()
        # 地址先规范化再校验：漏写 /v1、粘了 /chat/completions、重复 /v1
        # 这三类事故都到不了网络层，在这里就地修正。
        base = normalize_base_url(self.settings.base_url, provider_key=self.settings.llm_provider)
        url = f"{base.rstrip('/')}/chat/completions"
        # 地址校验放在发请求之前：漏写 http:// 时 httpx 要等到拼 URL 才抛
        # UnsupportedProtocol/ValueError，而且会被下面的 HTTPError 分支误诊成"网络不可用"。
        if not _parse_base_url(url):
            raise _BackendError(
                LlmErrorClass.CONFIG_MISSING,
                f"模型服务地址无效：{self.settings.base_url or '（空）'}。地址要以 http:// 或 "
                "https:// 开头，例如 http://127.0.0.1:11434/v1 或 https://api.deepseek.com/v1。",
                detail="base_url 缺少可识别的 scheme/host",
            )

        working = list(messages)
        if self.settings.no_think:
            working = _apply_no_think(working)
        caps = self._initial_caps(profile, schema)
        if caps.json_keyword:
            working = _apply_json_keyword(working)
        headers = self._auth_headers(profile)

        # 出网审计 + 「完全本机」守卫都挂在这唯一一处出口上：
        # 换任何调用方都绕不过去，这比在界面里写「不会外传」可信。
        net_audit.check(url, "模型")
        net_audit.record("llm", url, note=self.settings.model)

        # 参数适配循环：只处理"改请求就能过"的 4xx（response_format 不被接受、
        # temperature 超范围、提示词缺 json 关键词）。它与上面的重试预算是两码事——
        # 重试解决"服务端一时坏了"，适配解决"我们发的请求它根本不认"。
        adaptations = 0
        while True:
            body = self._build_body(caps, working, max_tokens, schema)
            response = self._post(url, headers, body)
            status = response.status_code
            if 200 <= status < 300:
                break

            diag = diagnose_error(status, response.text, model=self.settings.model)
            if diag.adapt is not None and adaptations < MAX_PARAM_ADAPTATIONS:
                next_caps = caps.without(diag.adapt)
                if next_caps != caps:
                    adaptations += 1
                    if diag.adapt == "json_keyword":
                        working = _apply_json_keyword(working)
                    log.warning(
                        "llm adapt status=%s action=%s response_format=%s temperature=%s scale=%s",
                        status,
                        diag.adapt,
                        next_caps.response_format,
                        next_caps.temperature,
                        next_caps.max_tokens_scale,
                    )
                    caps = next_caps
                    continue

            raise _BackendError(
                error_class(diag.kind),
                diag.hint_zh,
                http_status=status,
                detail=diag.message[:300],
                retry_after=_retry_after_seconds(response),
            )

        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise _BackendError(
                LlmErrorClass.INVALID_JSON, "模型服务返回了非 JSON 响应", detail=response.text[:300]
            ) from exc

        # 统一解析：content 可能是字符串或分块数组；推理模型可能只给
        # reasoning_content（旧实现会把这种响应误判成"空内容"然后白重试）。
        message = extract_message(payload)
        if message.finish_reason == "content_filter":
            raise _BackendError(
                LlmErrorClass.UNKNOWN,
                "模型拒绝生成该内容，请调整资料或限制条件",
                detail="content_filter",
            )
        if not message.text.strip():
            # 被长度上限截断时正文可以为空：这不是"模型不说话"，
            # 交给上层走放宽上限重问，别在这里提前判死。
            if message.truncated:
                return _CallResult(
                    text="",
                    http_status=status,
                    input_tokens=message.input_tokens,
                    output_tokens=message.output_tokens,
                    truncated=True,
                    used_reasoning=message.used_reasoning,
                )
            raise _BackendError(LlmErrorClass.EMPTY_RESPONSE, "模型返回空内容")
        if message.used_reasoning:
            log.warning("llm 正文取自推理通道 model=%s", self.settings.model)

        text = message.text
        if self.settings.cassette_mode == "record":
            self._record_cassette(request_hash, working, text, payload)
        return _CallResult(
            text=text,
            http_status=status,
            input_tokens=message.input_tokens,
            output_tokens=message.output_tokens,
            truncated=message.truncated,
            used_reasoning=message.used_reasoning,
        )

    def _profile(self) -> ProviderProfile:
        """当前生效的服务商档案：显式声明优先，`auto` 时按地址反推。"""
        declared = get_provider(self.settings.llm_provider)
        if declared is not None and declared.key != "auto":
            return declared
        return profile_of(detect_provider(self.settings.base_url))

    def _auth_headers(self, profile: ProviderProfile) -> dict[str, str]:
        return auth_headers(
            profile,
            self.settings.api_key,
            style_override=self.settings.llm_auth_style,
            extra=parse_extra_headers(self.settings.llm_extra_headers),
        )

    def _initial_caps(
        self, profile: ProviderProfile, schema: dict[str, Any] | None
    ) -> _RequestCaps:
        """首次请求该带哪些可选参数。

        三值能力的用法就在这里：`no` 直接不发（省一次必然失败的往返），
        `unknown` 先发（被拒了再由适配循环退让）——反过来做会让能用的服务商退化。
        """
        if schema is not None and profile.json_schema != "no":
            fmt = "json_schema"
        elif self.settings.json_mode and profile.json_object != "no":
            fmt = "json_object"
        else:
            fmt = ""
        return _RequestCaps(
            response_format=fmt,
            temperature=profile.temperature != "no",
            json_keyword=fmt == "json_object" and profile.needs_json_keyword,
        )

    def _build_body(
        self,
        caps: _RequestCaps,
        messages: list[Message],
        max_tokens: int | None,
        schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.settings.model, "messages": messages}
        if caps.temperature:
            body["temperature"] = self.settings.temperature
        if caps.max_tokens_scale > 0:
            limit = max_tokens or self.settings.max_tokens
            body["max_tokens"] = max(256, int(limit * caps.max_tokens_scale))
        if caps.response_format == "json_schema" and schema is not None:
            # 结构化输出：把 schema 直接交给服务端约束解码（Ollama 支持）。
            # 小模型靠提示词约束不住 key 名，交给语法约束才稳。
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "CreatorFlowOut", "schema": _strip_schema(schema)},
            }
        elif caps.response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        return body

    def _post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        """发一次请求，只把"传输层"的失败翻译成带分类的错误。

        读响应时自己记总时长：httpx 的 Timeout 只管"两次读到数据之间"，
        服务端每 10 秒吐一个字节就能让一次请求挂上几分钟——界面上看起来是死机。
        """
        timeout = float(self.settings.timeout_s)
        deadline = time.monotonic() + timeout
        try:
            with httpx.Client(
                timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
                transport=self._transport,
                headers=headers,
            ) as client:
                with client.stream("POST", url, json=body) as response:
                    chunks: list[bytes] = []
                    for chunk in response.iter_bytes():
                        chunks.append(chunk)
                        if time.monotonic() > deadline:
                            raise _BackendError(
                                LlmErrorClass.TIMEOUT,
                                f"模型响应超过 {timeout:.0f} 秒仍未结束，已中止这一次请求",
                                detail="总时长超过 timeout_s",
                            )
                    # iter_bytes() 已经解掉了压缩，重建响应时不能再带 Content-Encoding：
                    # 否则后续 .json() 会按 gzip 再解一次（incorrect header check）。
                    headers_out = [
                        (name, value)
                        for name, value in response.headers.multi_items()
                        if name.lower() not in {"content-encoding", "content-length"}
                    ]
                    return httpx.Response(
                        status_code=response.status_code,
                        headers=headers_out,
                        content=b"".join(chunks),
                        request=response.request,
                    )
        except httpx.TimeoutException as exc:
            raise _BackendError(
                LlmErrorClass.TIMEOUT, "模型响应超时，可重试或缩短资料", detail=str(exc)
            ) from exc
        except (httpx.UnsupportedProtocol, httpx.InvalidURL) as exc:
            # 地址写错（漏 http://、拼错协议）不是网络抖动：重试三次也一样。
            # 必须报成配置问题并让人看见地址本身，否则会被误诊成"超时"。
            raise _BackendError(
                LlmErrorClass.CONFIG_MISSING,
                f"模型服务地址无效：{url}。地址要以 http:// 或 https:// 开头。",
                detail=str(exc),
            ) from exc
        except httpx.HTTPError as exc:
            raise _BackendError(
                LlmErrorClass.TIMEOUT, "网络不可用；离线演示模式下仍可继续", detail=str(exc)
            ) from exc


    # ── 辅助 ────────────────────────────────────────────────
    def _request_hash(self, prompt_version: str, messages: list[Message]) -> str:
        """一次请求的内容指纹，同时用作录制/回放的夹具文件名。

        只取"决定这次请求内容"的输入：模型、提示词版本、渲染后的消息。
        **不取 mode**：录制只发生在 live，而回放在 replay；若把 mode 算进来，
        live 录下的带子 replay 永远算不出同一个键（F-02，replay 链路整条失效）。
        """
        raw = json.dumps(
            {"model": self.settings.model, "version": prompt_version, "messages": messages},
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _fixture_path(self, module: str) -> Path:
        return self.settings.cassette_dir / f"{module}.json"

    def _backoff(self, attempt: int, *, retry_after: float | None = None) -> float:
        """等服务端多久再发下一次。

        服务端给了 Retry-After（429/503 常见）就听它的——自己算的指数退避
        和服务商"请 30 秒后再试"常常差一个数量级，抢跑只会再吃一次限流。
        上限 60 秒：再长就不如直接把错误抛给用户，让他自己决定要不要重试。
        """
        if retry_after is not None:
            return min(max(retry_after, 0.0), 60.0)
        base = min(self.settings.backoff_base_s * 2 ** (attempt - 1), BACKOFF_CAP_S)
        return base + self._rng.uniform(0, 0.3)

    def _repair_messages(
        self,
        original: list[Message],
        bad_text: str,
        exc: Exception,
        *,
        error_class: LlmErrorClass,
        attempt: int,
        limit: int,
        thin: bool = False,
    ) -> list[Message]:
        """把"上一次为什么没过"整理成可操作的摘要，随修复指令一起回喂给模型。

        只喂 pydantic 的英文报错不够——模型看不懂就不改（真实案例：它一直写
        `nodes/edges/from/to` 这套自己的字段名，几十条校验错误重试两次全照旧）。
        所以这里先给出失败分类，再给出逐条原因，最后用硬约束锁住"不许改业务"。
        """
        kind = "格式/字段不符合约定" if error_class is LlmErrorClass.SCHEMA_MISMATCH else "输出不是合法 JSON"
        hints = {
            LlmErrorClass.INVALID_JSON: "整份输出必须是单个合法 JSON 对象，不要有解释文字、不要用 ```json 包裹。",
            LlmErrorClass.SCHEMA_MISMATCH: "字段名、字段类型、枚举取值必须与契约一致；不要自造字段名（如 nodes/edges，应为 entities/relations）。",
        }
        lines = [f"【上一次输出未通过校验】第 {attempt}/{limit} 次自动修复"]
        if thin:
            # 字段全对、就是写得太短：这时候再说"严格按契约输出"没用（格式本来就对），
            # 要说清"往哪儿加字"，否则 8B 会把同一份短稿原样再写一遍。
            lines += [
                "【失败类型】内容太单薄（格式没问题，是写少了）",
                "【修正要求】保留已经写对的结构与事实，把被点名的那几处写满——不是换个说法，是把缺的信息补进去。",
                "【怎么补】",
                "- 实体类：每条补齐 type、description 与 evidence（evidence 必须是原文逐字片段）；",
                "- 关系类：source / target 必须是 entities 里出现过的 name，type 用约定的中文标签；",
                "- 原文里没有依据的东西不要写，宁可不抽——编出来的实体比漏抽更糟。",
                "【必须保持】已有的实体与关系、原文约束一律不改，不要新增字段。",
                "【具体问题】",
                str(exc)[:1200],
            ]
        else:
            lines += [
                f"【失败类型】{error_class}（{kind}）",
                f"【修正要求】{hints.get(error_class, '严格按契约输出。')}",
                "【必须保持】原文约束与已抽对的条目一律不改；只修正被点名的字段，其余内容原样保留。",
                "【具体问题】",
                str(exc)[:1200],
            ]
        summary = "\n".join(lines)
        repair = self.registry.render_repair(errors=summary)
        # 修复指令是"system + user"两条，只回喂最后一条会把"不要编造"这类硬约束丢掉；
        # 坏输出留尾部：JSON 通常是从中段开始崩的，开头那句 `{` 对模型没有信息量，
        # 而截断/写错的位置恰恰在结尾。
        bad = bad_text if len(bad_text) <= RESPONSE_TEXT_LIMIT else "…（前文省略）\n" + bad_text[-RESPONSE_TEXT_LIMIT:]
        return [
            *original,
            {"role": "assistant", "content": bad},
            *repair,
        ]

    def _log_outcome(
        self,
        module: str,
        *,
        ok: bool,
        first_error: LlmErrorClass | None,
        retries: int,
        attempts: list[LlmAttempt],
        started: float,
    ) -> None:
        """结构化结果日志：首次失败类型 / 重试次数 / 最终结果 / 耗时。

        这里只打模块名与错误码——日志里不写 prompt、不写响应正文、不写密钥。
        """
        log.info(
            "llm outcome module=%s ok=%s first_error=%s retries=%s attempts=%s elapsed_ms=%s",
            module,
            ok,
            first_error.value if first_error else "-",
            retries,
            len(attempts),
            int((self._clock() - started) * 1000),
        )

    def _safe_text(self, text: str) -> str:
        return redact(text[:RESPONSE_TEXT_LIMIT], self.settings.api_key or "")

    def _dump_debug(self, module: str, text: str, detail: str) -> None:
        """把最终失败的现场写到 logs/debug/。

        默认不写（S-08）：原文是模型输出，可能带用户资料片段。只有显式
        `CREATORFLOW_DEBUG=1` 时才留，两个密钥都脱敏，长度封顶。
        """
        if not self.settings.debug:
            return
        try:
            target = self.settings.log_dir / "debug"
            target.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            path = target / f"{module}-{stamp}.txt"
            body = redact(
                f"# detail\n{detail[:2000]}\n\n# raw\n{text[:8000]}",
                self.settings.api_key or "",
                self.settings.search_api_key or "",
            )
            path.write_text(body, encoding="utf-8")
        except OSError:
            log.exception("无法写出调试现场 module=%s", module)

    def _record_cassette(
        self, request_hash: str, messages: list[Message], text: str, payload: dict[str, Any]
    ) -> None:
        target = self.settings.cassette_dir
        target.mkdir(parents=True, exist_ok=True)
        usage = payload.get("usage") or {}
        record = {
            "_meta": {
                "request_hash": request_hash,
                "model": self.settings.model,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            },
            "request": {
                "model": self.settings.model,
                "temperature": self.settings.temperature,
                "max_tokens": self.settings.max_tokens,
                "messages": messages,
            },
            "response": {"content": redact(text, self.settings.api_key or ""), "usage": usage},
        }
        path = target / f"{request_hash}.json"
        path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        log.info("已录制夹具 %s", path.name)
