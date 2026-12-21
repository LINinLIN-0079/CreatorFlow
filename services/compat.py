"""OpenAI 兼容协议里的"方言"：响应怎么读、错误怎么说、哪个参数该退让。

**为什么单独一层**

同一个 `POST /chat/completions`，各家的返回体和错误体并不一致。项目原先的解析是
`choices[0].message.content` + `error.message`，对 DeepSeek 够用，接第二家就开始丢信息：

- **内容可能在别处**：多模态模型返回的 `content` 是分块数组；
  推理模型（DeepSeek-R1、GLM 推理版、Qwen3 开思考、硅基流动上的开源推理模型）
  会把最终答案放在 `reasoning_content`，`content` 留空——旧代码会把这种情况
  判成 `EMPTY_RESPONSE` 然后白重试两次，最后给用户一句"模型返回空内容"，
  而实际上模型是回满了的。
- **错误体的形状有五种**：OpenAI 的 `{"error": {...}}`、百度的
  `{"error_code": 17, "error_msg": ...}`、部分网关的 `{"code": 1211, "message": ...}`、
  腾讯原生的 `{"Response": {"Error": {...}}}`、MiniMax 的 `{"base_resp": {...}}`。
  只读 `error.message` 会把所有服务商错误都说成"请求被拒绝（HTTP 400）"，
  用户拿着这句话无法判断是没钱了、模型名错了、还是参数不对。
- **有些 400 是"换个参数就好"**：`response_format` 不被接受、`temperature` 超范围。
  这类错误重试同一个请求一万次也一样，必须**改请求**再发。

本文件只做纯函数：输入 dict / 文本，输出结构化判断。不碰 httpx、不读 Settings、
不写日志——这样 `llm_client`、`llm_probe` 两处可以共用同一套判断，
而各自的错误分类与重试策略仍由自己决定。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from core.enums import LlmErrorClass

__all__ = [
    "AdaptAction",
    "ErrorDiagnosis",
    "ErrorKind",
    "MessageContent",
    "diagnose_error",
    "error_class",
    "extract_message",
    "parse_error_body",
]

ErrorKind = Literal[
    "auth",           # 密钥无效 / 无权限
    "quota",          # 余额、额度、欠费 —— 重试与换模型都没用
    "model_missing",  # 模型名不存在 / 未开通 / 接入点不对
    "rate_limit",     # 限流
    "context_length", # 输入超出上下文
    "param",          # 参数不被接受
    "content_filter", # 内容审核
    "server",         # 5xx
    "unknown",
]

# 参数降级动作名。由调用方解释成具体改法（去掉哪个键 / 追加什么提示）。
# 只保留"我们真的会发、也真的能改"的三个参数：
# top_p 从来没进过请求体，把它列成可降级动作只会让 400 走进一个空分支
# （降级前后 caps 相同），最后还是同一句报错——死动作，不如直接报清楚。
AdaptAction = Literal["response_format", "json_keyword", "temperature", "max_tokens"]

_QUOTA_RE = re.compile(
    r"余额|欠费|额度|充值|可用额度|quota|insufficient[_ ]?(quota|balance)|arrears|"
    r"overdue|billing|payment required|not enough (balance|credit)",
    re.IGNORECASE,
)
_AUTH_RE = re.compile(
    r"invalid[_ ]?api[_ ]?key|incorrect[_ ]?api[_ ]?key|authentication|unauthori[sz]ed|"
    r"api[_ ]?key.*(invalid|错误|无效)|鉴权|未授权|密钥.*(无效|错误|过期)|"
    r"invalid[_ ]?token|token.*(expired|无效|过期)",
    re.IGNORECASE,
)
_MODEL_RE = re.compile(
    r"model.*(not[_ ]?(found|exist|available|supported)|does not exist|不存在|未找到|无效)|"
    r"no such model|invalid[_ ]?model|unknown[_ ]?model|模型.*(不存在|未找到|无效|未开通)",
    re.IGNORECASE,
)
_RATE_RE = re.compile(
    r"rate[_ ]?limit|too many requests|请求(过于)?频繁|限流|qpm|tpm|concurrency|"
    r"daily.*limit|日(请求)?限额|调用频率",
    re.IGNORECASE,
)
_CONTEXT_RE = re.compile(
    r"context[_ ]?(length|window)|too many tokens|maximum context|"
    r"token[s]?.*(exceed|超|limit)|上下文长度|输入(内容)?过长|请求过长",
    re.IGNORECASE,
)
_FILTER_RE = re.compile(
    r"content[_ ]?filter|content[_ ]?policy|safety|敏感|违规|审核不通过|风险内容",
    re.IGNORECASE,
)
_PARAM_RE = re.compile(
    r"invalid[_ ]?(parameter|request|value|argument)|unsupported|not[_ ]?support|"
    r"不支持|参数.*(错误|无效|非法)|unknown[_ ]?field|unrecognized",
    re.IGNORECASE,
)

# "提示词里必须出现 json 字样"这一类要求：通义最直白（messages must contain the
# word 'json'），DeepSeek 与混元的文档措辞不同但逃不开 "json" + must contain/包含。
_JSON_KEYWORD_RE = re.compile(
    r"must contain the word ['\"]?json|contain.*json.*keyword|提示词.*json|"
    r"json.*(关键词|keyword).*(必须|需要|require)",
    re.IGNORECASE,
)

# 参数名 → 降级动作。注意 `max_completion_tokens` 也要认（部分网关用它替代 max_tokens）。
_PARAM_ACTIONS: tuple[tuple[re.Pattern[str], AdaptAction], ...] = (
    (re.compile(r"response[_ ]?format|json[_ ]?(object|schema)", re.IGNORECASE), "response_format"),
    (re.compile(r"temperature", re.IGNORECASE), "temperature"),
    (re.compile(r"max[_ ]?(completion[_ ]?)?tokens", re.IGNORECASE), "max_tokens"),
)

_TEXT_LIMIT = 600


@dataclass(frozen=True, slots=True)
class MessageContent:
    """从一次成功响应里读出来的东西。

    `used_reasoning` 单独标记：内容是从思考通道取来的，说明模型没有按
    `response_format` 走正常输出，值得在日志里留一条——它往往是"该关思考了"
    或"这个模型不支持结构化输出"的前兆。
    """

    text: str
    reasoning: str = ""
    truncated: bool = False
    used_reasoning: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    # 原始 finish_reason。单独暴露是因为 `content_filter`（被审核拦）和
    # `length`（被截断）需要不同的处置，而两者都可能带一个"看起来正常"的空正文。
    finish_reason: str = ""


@dataclass(frozen=True, slots=True)
class ErrorDiagnosis:
    """一次失败的诊断结果。

    `adapt` 非空表示"这不是重试能解决的，但改请求能解决"：调用方据此降级一次
    再发，而不是把它当成不可恢复错误直接抛给用户。
    """

    kind: ErrorKind
    code: str
    message: str
    adapt: AdaptAction | None = None
    hint_zh: str = ""


def _as_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _flatten_content(value: Any) -> str:
    """把 message.content 摊平成字符串。

    三种形状都真实存在：
    - `"文本"` —— 主流；
    - `[{"type": "text", "text": "..."}, ...]` —— 多模态接口的分块数组；
    - `{"text": "..."}` —— 少数网关的包装。
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return _as_str(value.get("text") or value.get("content"))
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                # 只取文本块；image_url 之类的非文本块没有可读内容，跳过而不是报错。
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif item.get("type") in (None, "text") and "content" in item:
                    parts.append(_as_str(item.get("content")))
        return "".join(parts)
    return ""


def _first_text(payload: dict[str, Any], names: tuple[str, ...]) -> str:
    for name in names:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _usage(payload: dict[str, Any]) -> tuple[int | None, int | None]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None, None
    # Chat Completions 用 prompt/completion；Responses 与部分网关用 input/output。
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens"))
    return (
        prompt if isinstance(prompt, int) else None,
        completion if isinstance(completion, int) else None,
    )


def extract_message(payload: Any) -> MessageContent:
    """从成功响应里取出正文、思考、截断标记与 token 用量。

    取不到正文时**不抛异常**：返回空 text，由调用方按 `EMPTY_RESPONSE` 处理。
    这里抛异常会让"服务商换了个包装"变成难以归因的崩溃。
    """
    if not isinstance(payload, dict):
        return MessageContent(text="")

    input_tokens, output_tokens = _usage(payload)
    content = ""
    reasoning = ""
    truncated = False
    finish_reason = ""

    choices = payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        choice = choices[0]
        finish = choice.get("finish_reason")
        finish_reason = finish if isinstance(finish, str) else ""
        # `length` 是 OpenAI 语义，`max_tokens` 是部分国内厂商的写法。
        truncated = finish_reason in ("length", "max_tokens")
        message = choice.get("message")
        if not isinstance(message, dict):
            message = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        if isinstance(message, dict):
            content = _flatten_content(message.get("content"))
            reasoning = _first_text(
                message, ("reasoning_content", "reasoning", "thinking", "reasoning_text")
            )
        if not content:
            content = _flatten_content(choice.get("text"))

    # Responses API 形状：`output[].content[].text`，或顶层的 output_text。
    if not content:
        output = payload.get("output")
        if isinstance(output, list):
            parts: list[str] = []
            for item in output:
                if isinstance(item, dict) and isinstance(item.get("content"), list):
                    parts.append(_flatten_content(item["content"]))
            content = "".join(parts)
    if not content:
        content = _as_str(payload.get("output_text"))

    # 顶层兜底：个别网关把结果直接放在 response / text 上。
    if not content:
        content = _flatten_content(payload.get("text") or payload.get("response"))

    # 只有思考没有正文：把它当正文交出去。虽然可能是"半成品"，但比"空内容"更有用——
    # 若里面确实是 JSON，后面的校验就能通过；若不是，修复重试会带着原因再来一次。
    used_reasoning = not content.strip() and bool(reasoning.strip())
    return MessageContent(
        text=content if content.strip() else reasoning,
        reasoning=reasoning,
        truncated=truncated,
        used_reasoning=used_reasoning,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        finish_reason=finish_reason,
    )


def parse_error_body(body: str) -> tuple[str, str]:
    """从错误响应体里取出 `(code, message)`，兼容五种真实形状。

    解析不出来时退回原文（截断），保证"至少有东西可看"。
    """
    raw = (body or "").strip()
    if not raw:
        return "", ""

    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return "", raw[:_TEXT_LIMIT]

    if not isinstance(payload, dict):
        return "", raw[:_TEXT_LIMIT]

    # 1) OpenAI / 硅基流动 / 智谱 / 火山 / OpenRouter
    error = payload.get("error")
    if isinstance(error, dict):
        code = _as_str(error.get("code") or error.get("type") or error.get("status"))
        message = _as_str(error.get("message") or error.get("msg") or error.get("detail"))
        if message:
            return code, message
    if isinstance(error, str) and error.strip():
        return "", error.strip()

    # 2) 百度千帆：{"error_code": 17, "error_msg": "..."}
    if "error_code" in payload or "error_msg" in payload:
        code = _as_str(payload.get("error_code"))
        message = _as_str(payload.get("error_msg") or payload.get("error_description"))
        if message or code:
            return code, message or raw[:_TEXT_LIMIT]

    # 3) 腾讯原生：{"Response": {"Error": {"Code": "...", "Message": "..."}}}
    response = payload.get("Response")
    if isinstance(response, dict):
        inner = response.get("Error")
        if isinstance(inner, dict):
            code = _as_str(inner.get("Code"))
            message = _as_str(inner.get("Message"))
            if message or code:
                return code, message or raw[:_TEXT_LIMIT]

    # 4) MiniMax 原生：{"base_resp": {"status_code": 1004, "status_msg": "..."}}
    base_resp = payload.get("base_resp")
    if isinstance(base_resp, dict):
        code = _as_str(base_resp.get("status_code"))
        message = _as_str(base_resp.get("status_msg"))
        if message or code:
            return code, message or raw[:_TEXT_LIMIT]

    # 5) 部分网关：{"code": 1211, "message": "..."} / {"msg": "..."}
    code = _as_str(payload.get("code"))
    message = _as_str(payload.get("message") or payload.get("msg") or payload.get("detail"))
    if message or code:
        return code, message or raw[:_TEXT_LIMIT]

    return "", raw[:_TEXT_LIMIT]


def _adapt_action(status: int, message: str) -> AdaptAction | None:
    """判断这条 4xx 是否属于"换个参数就能过"。

    只在 4xx 上判断：5xx 的参数报错没有意义（服务端自己坏了）。
    也不要求出现 `invalid` / `unsupported` 这类词——"response_format type is
    unavailable now" 这种说法一个都不含，但它明显就是该参数不被接受。既然调用方
    已经排除了余额/密钥/模型/上下文/审核/限流，4xx 里再点名到某个参数，就按
    参数问题处理：降级一次的成本远小于把服务商判死。
    """
    if not (400 <= status < 500) or status in (401, 403, 404, 429):
        return None

    # 先认"json 关键词缺失"：它不是 response_format 不受支持，而是用法不对。
    # 顺序反了会被 `json_object` 这个参数名抢先命中，降级成"去掉 response_format"，
    # 白白丢掉结构化输出。
    if _JSON_KEYWORD_RE.search(message):
        return "json_keyword"
    for pattern, action in _PARAM_ACTIONS:
        if pattern.search(message):
            return action
    return None


def _short(text: str, limit: int = 200) -> str:
    """错误原文只留一小段：完整原文另有 `message` 字段供日志/调试使用。"""
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _clause(text: str) -> str:
    """把服务商原文接成一句中文：原文自带结尾标点就不再补，避免出现「provided.。」。"""
    flat = _short(text)
    if not flat:
        return "服务商未给出细节。"
    return flat if flat[-1] in "。！？.!?;；" else flat + "。"


def diagnose_error(status: int, body: str, *, model: str = "") -> ErrorDiagnosis:
    """把一次 HTTP 失败翻译成"到底哪里不对 + 要不要改请求"。

    顺序很重要：先看业务关键词（余额/密钥/模型），再看状态码兜底。因为国内厂商
    普遍把余额不足也返回 400，只看状态码会把它误判成"参数错误"。
    """
    code, message = parse_error_body(body)
    haystack = f"{code} {message}".strip()
    model_note = f"`{model}`" if model else "该模型"

    if _QUOTA_RE.search(haystack):
        return ErrorDiagnosis(
            kind="quota",
            code=code,
            message=message,
            hint_zh=(
                f"服务商账户余额/额度不足：{_clause(message)}"
                "请到控制台充值或换一个有额度的密钥——重试和换模型都不会好。"
            ),
        )
    if status in (401, 403) or _AUTH_RE.search(haystack):
        return ErrorDiagnosis(
            kind="auth",
            code=code,
            message=message,
            hint_zh=f"密钥无效或无权限（HTTP {status}）：{_clause(message)}请确认密钥可用、未欠费。",
        )
    if _MODEL_RE.search(haystack):
        return ErrorDiagnosis(
            kind="model_missing",
            code=code,
            message=message,
            hint_zh=(
                f"模型 {model_note} 不存在或未开通：{_clause(message)}"
                "请用「刷新模型」拉一次真实清单，或去控制台确认接入点 ID。"
            ),
        )
    if _CONTEXT_RE.search(haystack):
        return ErrorDiagnosis(
            kind="context_length",
            code=code,
            message=message,
            hint_zh=f"输入超出上下文长度：{_clause(message)}请缩短资料，或换长上下文模型。",
        )
    if _FILTER_RE.search(haystack):
        return ErrorDiagnosis(
            kind="content_filter",
            code=code,
            message=message,
            hint_zh=f"被服务商内容审核拦截：{_clause(message)}请调整资料或限制条件后重试。",
        )
    if _RATE_RE.search(haystack) or status == 429:
        return ErrorDiagnosis(
            kind="rate_limit",
            code=code,
            message=message,
            hint_zh=f"被限流或并发超限（HTTP {status}）：{_clause(message)}稍等再试，或降低并发。",
        )

    adapt = _adapt_action(status, message)
    if adapt is not None:
        return ErrorDiagnosis(
            kind="param",
            code=code,
            message=message,
            adapt=adapt,
            hint_zh=f"参数不被该服务商接受：{_clause(message)}",
        )

    if status >= 500:
        return ErrorDiagnosis(
            kind="server",
            code=code,
            message=message,
            hint_zh=f"服务商暂时不可用（HTTP {status}）：{_clause(message)}",
        )
    if 400 <= status < 500:
        return ErrorDiagnosis(
            kind="param" if _PARAM_RE.search(haystack) else "unknown",
            code=code,
            message=message,
            hint_zh=f"请求被服务商拒绝（HTTP {status}）：{_clause(message)}",
        )
    return ErrorDiagnosis(
        kind="server",
        code=code,
        message=message,
        hint_zh=f"服务商返回 HTTP {status}：{_clause(message)}",
    )


# 诊断类别 → 项目的 8 类错误码。集中一处，避免 llm_client 与 llm_probe 各写一份
# 而各自漂移（两处对同一个 402 给出不同分类，是最难查的那类不一致）。
_ERROR_CLASS_BY_KIND: dict[str, LlmErrorClass] = {
    "auth": LlmErrorClass.AUTH,
    # 余额不足归到 AUTH：它不是"等一等就好"，而是"人去改配置"。
    "quota": LlmErrorClass.AUTH,
    "model_missing": LlmErrorClass.UNKNOWN,
    "rate_limit": LlmErrorClass.RATE_LIMIT,
    "context_length": LlmErrorClass.UNKNOWN,
    "param": LlmErrorClass.UNKNOWN,
    "content_filter": LlmErrorClass.UNKNOWN,
    # 5xx 沿用原有口径（可重试），保持既有重试策略不变。
    "server": LlmErrorClass.TIMEOUT,
    "unknown": LlmErrorClass.UNKNOWN,
}


def error_class(kind: str) -> LlmErrorClass:
    """把诊断类别收敛到 8 类错误码之一；未知一律 UNKNOWN。"""
    return _ERROR_CLASS_BY_KIND.get(kind, LlmErrorClass.UNKNOWN)
