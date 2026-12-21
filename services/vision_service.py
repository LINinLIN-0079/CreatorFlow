"""图片识别：把图片交给支持视觉的 OpenAI 兼容模型，转成一段文字。

图片没有"文字层"，不能像 txt 那样直接读成字符串，所以单独一层：
识别出来的文字会作为一条普通消息进入后续链路（审核、图谱、导出都不变）。

发请求前必须成立三件事：
1. 不是离线演示模式，且有密钥——`mock` 模式没有网络，识别不了图片；
2. 「完全本机」守卫没开。开了就要在这里被拦下，并记一笔出网尝试；
3. 图片不超过 4 MB（base64 之后还会涨 1/3，主流服务商上限在 5–20 MB 之间）。

模型取 `effective_vision_model`：设置页单独填了视觉模型就用它，没填退回主模型。
"""

from __future__ import annotations

import base64
import re
from pathlib import Path

import httpx

from config.providers import (
    auth_headers,
    detect_provider,
    get_provider,
    normalize_base_url,
    parse_extra_headers,
    profile_of,
)
from config.settings import Settings
from services import net_audit
from services.errors import ServiceError
from services.file_service import suffix_of

MAX_IMAGE_BYTES = 4 * 1024 * 1024

_MIME: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

PROMPT = (
    "请把这张图片里的文字**逐字**转写出来，用于后续的信息提取。\n"
    "要求：\n"
    "1. 只输出图片里看得到的文字，保持原有顺序与分行；看不清的地方写「（看不清）」。\n"
    "2. 表格用「单元格 | 单元格」的形式一行一行写，第一行是表头。\n"
    "3. 不要写任何说明、总结、分类或「这张图是什么」的描述，也不要加小标题。\n"
    "4. 整段转写用 <transcript> 和 </transcript> 包起来。"
)

# 模型有时不听招呼，仍会在转写后面接一段「图片说明 / 信息提取」。
# 这段总结会被下游提取器当成正文事实，凭空长出「开票信息 —属于→ 合同附件」这类关系，
# 所以在这里就切掉：只留转写本身。
_TRANSCRIPT_RE = re.compile(r"<transcript>(.*?)</transcript>", re.S | re.I)
_TAIL_HEADING_RE = re.compile(
    r"^[ \t>*#\-]*"
    r"(?:图片说明|图片描述|图像说明|图片内容|说明|信息提取|提取信息|结构化信息|结构化总结|总结|摘要)"
    r"[ \t]*[:：]",
    re.M,
)
_PREAMBLE_RE = re.compile(
    r"^[ \t>*#\-]*(?:以下是|下面是|图片中的文字|逐字转写|转写如下|文字如下|识别结果|转写结果)[^\n]{0,40}[:：][ \t]*$",
    re.M,
)
_SEPARATOR_CELL_RE = re.compile(r"^:?-{2,}:?$")


def clean_transcript(text: str) -> str:
    """把视觉模型的输出收敛成"只有转写"的正文。

    三步：取 `<transcript>` 里的内容（有的话）→ 切掉尾部的说明/总结段 →
    把 `a | b | c` 这样的表格行换成制表符分隔，与 Excel 解析出来的形态对齐。
    """
    body = text.strip()
    wrapped = _TRANSCRIPT_RE.search(body)
    if wrapped:
        body = wrapped.group(1).strip()

    tail = _TAIL_HEADING_RE.search(body)
    if tail and tail.start() > 0:
        body = body[: tail.start()].rstrip()
    body = _PREAMBLE_RE.sub("", body)

    lines: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            lines.append("")
            continue
        cells = _table_cells(line)
        if cells is None:
            lines.append(line)
        elif cells:
            lines.append("\t".join(cells))
        # 空列表＝Markdown 表头分隔行，直接丢掉

    joined = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


def _table_cells(line: str) -> list[str] | None:
    """判断一行是不是表格行。

    - 返回 `None`：不是表格，原样保留；
    - 返回 `[]`：是 Markdown 表头的分隔行（`| --- | --- |`），应当丢掉；
    - 返回非空列表：单元格内容，用制表符重新拼。
    """
    text = line.strip()
    if "|" not in text or len(text) > 300:
        return None
    if "。" in text:
        # 句号说明这是一句话，不是表格行。
        return None
    cells = [cell.strip() for cell in text.strip("|").split("|")]
    if len(cells) < 2:
        return None
    if any(len(cell) > 60 for cell in cells):
        # 单元格过长，多半是正文里恰好有竖线。
        return None
    if all(_SEPARATOR_CELL_RE.match(cell) for cell in cells if cell):
        return []  # Markdown 表头分隔行：| --- | --- |
    if not any(cells):
        return None
    return cells



def describe_image(settings: Settings, filename: str, data: bytes, *, prompt: str | None = None) -> str:
    """识别一张图片，返回可直接当消息正文的中文文本。"""
    if not data:
        raise ServiceError("图片是空的。")
    if len(data) > MAX_IMAGE_BYTES:
        raise ServiceError(
            f"{filename} 超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB。"
            "请先压缩，或只截取需要识别的那一块。"
        )
    if settings.effective_mode == "mock":
        raise ServiceError(
            "离线演示模式不能识别图片（没有网络）。"
            "请在设置页换成真实服务商并填密钥，或者把图片里的文字复制出来用「粘贴」导入。"
        )
    if not settings.api_key:
        raise ServiceError("没有模型密钥，识别图片需要真实模型。请先在设置页填好密钥。")

    suffix = suffix_of(filename)
    mime = _MIME.get(suffix, "image/png")
    base = normalize_base_url(settings.base_url, provider_key=settings.llm_provider)
    url = f"{base.rstrip('/')}/chat/completions"
    model = settings.effective_vision_model or settings.model

    profile = get_provider(settings.llm_provider) or profile_of(detect_provider(settings.base_url))
    headers = auth_headers(
        profile,
        settings.api_key,
        style_override=settings.llm_auth_style,
        extra=parse_extra_headers(settings.llm_extra_headers),
    )

    encoded = base64.b64encode(data).decode("ascii")
    body = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt or PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
                ],
            }
        ],
        "temperature": 0.1,
        "max_tokens": 2000,
    }

    # 图片要出网：守卫与记账都走 net_audit，和模型请求同一条路径。
    net_audit.check(url, "图片")
    net_audit.record("vision", url, note=model)

    timeout = float(max(60, min(300, settings.timeout_s * 2)))
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise ServiceError(
            f"图片没能发出去：{type(exc).__name__}。检查网络是否可用、服务地址是否写对。"
        ) from exc

    if response.status_code >= 400:
        raise ServiceError(_error_hint(response, model))

    try:
        payload = response.json()
        text = (payload["choices"][0]["message"].get("content") or "").strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ServiceError("模型返回的内容读不懂（不是 OpenAI 兼容格式）。") from exc

    if not text:
        raise ServiceError(f"模型（{model}）没有返回任何识别结果。")
    cleaned = clean_transcript(text)
    if not cleaned:
        raise ServiceError(f"模型（{model}）返回了内容，但里面没有可用的文字。")
    return cleaned


def _error_hint(response: httpx.Response, model: str) -> str:
    status = response.status_code
    detail = ""
    try:
        body = response.json()
        message = body.get("error", {})
        if isinstance(message, dict):
            detail = str(message.get("message") or "")[:200]
        elif message:
            detail = str(message)[:200]
    except ValueError:
        detail = response.text[:200]

    hints = {
        400: f"服务端拒绝了这次请求。常见原因是模型 {model} 不支持图片输入——在设置页换一个视觉模型再试。",
        401: "密钥无效或已过期。请在设置页重新填一次密钥。",
        402: "账户余额不足，图片识别按输入 token 计费。",
        403: "密钥没有调用该模型的权限。",
        404: f"服务端没有模型 {model} 这个条目，检查设置页的视觉模型名。",
        413: "图片太大，服务端拒收。请压缩或裁剪后再试。",
        429: "请求太频繁或额度用尽，过一会儿再试。",
    }
    if status >= 500:
        return "模型服务端出错了（5xx），不是图片的问题，稍后重试。"
    return hints.get(status, f"图片识别失败（HTTP {status}）。") + (f" 服务端原话：{detail}" if detail else "")
