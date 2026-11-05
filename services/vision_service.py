"""图片 → 资料：用视觉模型把一张图读成可引用的文字资料。

用途（对应 ① 页「导入图片」）：用户手上常有截图/照片——包装标签、价格牌、
活动海报、手写笔记。它们本身就是**资料**，但项目只认文字资料，所以这一步做的是
"把图片里的可见信息如实转录成文字"，而不是"发挥想象力写一段文案"。

三条口径（写进提示词，也写进界面提示）：
1. 只写图上**看得见**的内容；看不清就写「看不清」，不许猜。
2. 读出的事实按「关键信息 / 原文文字 / 不确定之处」三段组织，便于人核对。
3. 这是**用户提供的资料**，不是联网查到的公开信息——入库时 `source_type`
   记 `image_analysis`，界面上标明"由图片识别，请人工核对"。

分层：本文件属于 `services/`，不 import `streamlit`；网络只经 httpx，
`transport` 参数只为测试注入。
"""

from __future__ import annotations

import base64
import mimetypes
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from config.logging_conf import redact
from config.settings import Settings

__all__ = [
    "IMAGE_MAX_BYTES",
    "IMAGE_SUFFIXES",
    "ImageAnalysis",
    "VisionError",
    "analyze_image",
    "guess_title",
    "validate_image_upload",
]

# 单张图上限：base64 之后体积会涨约 1/3，5 MB 原图≈6.7 MB 请求体，足够覆盖手机截图与照片。
IMAGE_MAX_BYTES = 5 * 1024 * 1024
VISION_TIMEOUT_S = 90.0
VISION_MAX_TOKENS = 1200

SYSTEM_PROMPT = (
    "你是资料转录助手。用户会给你一张图片，请把图上的信息**如实**转成中文文字资料。\n"
    "硬性要求：\n"
    "1. 只写图上真实可见的内容，不要补充常识、不要编造、不要推测品牌或产地；\n"
    "2. 看不清或遮挡的部分，明确写「看不清」，不要用合理猜测填补；\n"
    "3. 按下面三段输出（用 Markdown）：\n"
    "   ## 关键信息\n   （数字、价格、规格、日期、地点、名称等，能用列表就用列表）\n"
    "   ## 图上原文\n   （把可见文字尽量照抄，用引用块或列表）\n"
    "   ## 不确定之处\n   （哪几处看不清、哪几处可能有歧义；若都没有就写「无」）\n"
    "4. 不要输出任何审核状态字段（如 review_status）。"
)


class VisionError(RuntimeError):
    """图片分析失败。`message_zh` 是给人看的中文原因。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


@dataclass(frozen=True, slots=True)
class ImageAnalysis:
    """一次图片分析的结果。"""

    text: str
    model: str
    latency_ms: int


def guess_title(filename: str) -> str:
    """从文件名猜一个标题；猜不出就用「图片资料」。人可以在入库前改。"""
    stem = Path(filename).stem.strip()
    return stem or "图片资料"


IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})


def validate_image_upload(filename: str, data: bytes) -> None:
    """在**写盘之前**检查上传的图片。

    以前是先 `write_bytes` 再在 `_data_url` 里查大小（审计 S-05）：一张 200 MB
    的文件会先落到 `data/uploads/`，然后才被拒绝，失败几次就多几个孤儿文件。
    这里把大小/空文件/后缀的检查提前，失败时磁盘上什么都不会留下。
    """
    if not data:
        raise VisionError("这张图是空文件（0 字节），请换一张。")
    if len(data) > IMAGE_MAX_BYTES:
        limit = IMAGE_MAX_BYTES // (1024 * 1024)
        raise VisionError(
            f"图片有 {len(data) / 1024 / 1024:.1f} MB，超过 {limit} MB 上限；请压缩后再试。"
        )
    suffix = Path(filename).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise VisionError("只支持 png / jpg / webp 图片，请换一张。")


def _data_url(image_path: Path) -> str:
    size = image_path.stat().st_size
    if size == 0:
        raise VisionError("这张图是空文件（0 字节），请换一张。")
    if size > IMAGE_MAX_BYTES:
        limit = IMAGE_MAX_BYTES // (1024 * 1024)
        raise VisionError(f"图片有 {size / 1024 / 1024:.1f} MB，超过 {limit} MB 上限；请压缩后再试。")
    mime, _ = mimetypes.guess_type(image_path.name)
    # 视觉接口普遍只认这几类；猜不出来按 png 传，让服务端报错比本地硬拦更清楚。
    if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
        mime = "image/png"
    payload = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{payload}"


def analyze_image(
    settings: Settings,
    *,
    image_path: Path | str,
    note: str = "",
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = VISION_TIMEOUT_S,
) -> ImageAnalysis:
    """调视觉模型读图。失败一律抛 `VisionError`，文案可直接显示给用户。"""
    path = Path(image_path)
    if not path.is_file():
        raise VisionError(f"找不到图片文件：{path.name}")
    if settings.effective_mode != "live" or not settings.api_key:
        raise VisionError(
            "图片分析需要真实模型：请在侧栏「模型连接」里填入密钥并应用"
            "（离线演示模式不联网，做不了读图）。"
        )
    if not settings.api_key.isascii():
        # 头里出现非 ASCII 时 httpx 只会抛 LocalProtocolError，看不出是密钥的问题
        raise VisionError("密钥里混入了非 ASCII 字符（可能粘贴了别的文字），请重新填一次。")

    model = settings.effective_vision_model
    prompt = "请按系统提示转录这张图片。" + (f"\n用户补充说明：{note.strip()}" if note.strip() else "")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": _data_url(path)}},
                ],
            },
        ],
        "max_tokens": VISION_MAX_TOKENS,
        "temperature": 0.1,
        "stream": False,
    }
    url = settings.base_url.rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json",
    }

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s), transport=transport) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise VisionError(f"读图超时（>{timeout_s:.0f}s）：换小一点的图，或稍后重试。") from exc
    except httpx.HTTPError as exc:
        raise VisionError(
            redact(f"无法连接 {settings.base_url}（{type(exc).__name__}）。", settings.api_key)
        ) from exc

    latency = int((time.perf_counter() - started) * 1000)
    if resp.status_code != 200:
        detail = redact(resp.text[:300], settings.api_key)
        if resp.status_code in (401, 403):
            raise VisionError(f"密钥无效或无权限（HTTP {resp.status_code}）。")
        if resp.status_code == 404:
            raise VisionError(
                f"读图接口不存在（HTTP 404）：当前模型名 `{model}` 可能不是视觉模型，"
                "请在「模型连接」里换成支持图片的模型。"
            )
        raise VisionError(f"读图失败（HTTP {resp.status_code}）：{detail}")

    try:
        data = resp.json()
    except ValueError as exc:
        raise VisionError("读图返回的不是 JSON，可能是接口地址填错了。") from exc

    try:
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except (AttributeError, IndexError, TypeError) as exc:
        raise VisionError("读图返回结构不认识，升级服务商或换模型再试。") from exc
    text = content.strip() if isinstance(content, str) else ""
    if not text:
        raise VisionError(
            f"模型 `{model}` 返回了空内容：它很可能不支持图片输入，"
            "请在「模型连接」里换一个支持视觉的模型（例如 DeepSeek 的 Flash 系列）。"
        )
    return ImageAnalysis(text=text, model=model, latency_ms=latency)
