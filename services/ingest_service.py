"""导入消息：把用户手上的东西变成一条条可提取的消息。

支持的入口（都由界面调这里，不在 UI 里解析文本）：
- 粘贴一段文字（一条消息）；
- 粘贴多行（每行一条）；
- 上传文件：
  - `.txt` / `.log` 等纯文本：整篇一条；
  - `.md`：整篇一条，剥掉 YAML front matter（标题会被取出来）；
  - `.json`：数组 / `{messages|items|data:[...]}` / 单个对象；
  - `.jsonl` / `.ndjson`：每行一个 JSON 对象（聊天记录导出常见）；
  - `.csv` / `.tsv`：自动识别分隔符，按表头里的 text/content/消息/正文 取列；
  - `.html` / `.htm`：去标签取正文；
- 内置示例（明确标注"演示"）。

编码：UTF-8（含 BOM）、UTF-16（带 BOM）、GB18030/GBK 依次尝试；
Excel / Word / PDF 这类二进制文件会**明确拒绝**并给出转换建议，
而不是把它们当文本读出一堆乱码。

解析失败一律给出中文原因，不做"猜一个字段"的宽容处理——导入错了，
后面每一步都是在错的数据上做的。
"""

from __future__ import annotations

import csv
import html as html_module
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

from core.enums import Channel, MessageStatus
from core.ids import new_id, utcnow
from core.schemas import Message
from services.errors import ServiceError
from storage.repository import Repository

MAX_TEXT = 100_000
MAX_MESSAGES_PER_IMPORT = 200
# 单文件上限：再大就不是"一条消息"，而且会先把内存吃光。
MAX_BYTES = 5 * 1024 * 1024

# 二进制文件的"指纹"：认出来才能给出"请另存为 CSV"这种有用的建议。
_BINARY_HEADS: tuple[tuple[bytes, str], ...] = (
    (b"PK\x03\x04", "压缩包 / Office 文档（xlsx、docx、pptx 都是 zip）"),
    (b"%PDF", "PDF"),
    (b"\xd0\xcf\x11\xe0", "旧版 Office 文档（xls、doc、ppt）"),
    (b"\x89PNG", "PNG 图片"),
    (b"\xff\xd8\xff", "JPEG 图片"),
    (b"GIF8", "GIF 图片"),
)

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
_SCRIPT_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.S | re.I)
_BREAKS = re.compile(r"<\s*(?:br|/p|/div|/li|/tr|/h[1-6])\s*/?\s*>", re.I)
_TAGS = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Draft:
    """还没入库的一条消息。"""

    text: str
    title: str = ""
    sender: str = ""
    sent_at: datetime | None = None
    note: str = ""
    channel: Channel = Channel.paste


def guess_title(text: str) -> str:
    """标题兜底：第一行，去掉常见的"标题："前缀。"""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    for prefix in ("标题：", "标题:", "主题：", "主题:", "【", "["):
        if first.startswith(prefix):
            first = first[len(prefix) :].strip("】] ")
    return first[:40] or "未命名消息"


def split_lines(text: str) -> list[str]:
    """多行粘贴：每个非空行一条。行内的空白折叠成单个空格。"""
    lines = []
    for raw in text.splitlines():
        cleaned = " ".join(raw.split())
        if cleaned:
            lines.append(cleaned)
    return lines


# ── 解码：先认二进制，再按 UTF-8 → GB18030 依次试 ─────────────────────
def _decode(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass  # 有 BOM 但不是合法 UTF-16：继续按单字节编码试

    for head, label in _BINARY_HEADS:
        if data.startswith(head):
            raise ServiceError(
                f"「{filename}」看起来是{label}，不是文本文件。"
                "请先在原程序里导出 / 另存为 .csv、.txt 或 .json，再导入。"
            )

    # UTF-16 之外的二进制常含空字节；正常文本（UTF-8/GBK）不会。
    if b"\x00" in data[:2048]:
        raise ServiceError(
            f"「{filename}」是二进制文件，读不成文本。"
            "当前支持 .txt / .md / .json / .jsonl / .csv / .html 等文本格式。"
        )

    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue

    hint = ""
    if suffix in {".xlsx", ".xls", ".docx", ".doc", ".pdf", ".pptx", ".zip"}:
        hint = "这个扩展名通常是二进制文档，请先导出为 CSV / 纯文本。"
    raise ServiceError(
        f"「{filename}」的编码认不出来（已尝试 UTF-8 与 GB18030）。"
        "请用记事本另存为 UTF-8 后再导入。" + (hint and f" {hint}")
    )


def _normalize_newlines(text: str) -> str:
    """统一成 \\n：CRLF 留在正文里会让标题、导出与 diff 都多一个隐形字符。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# ── JSON / JSONL ──────────────────────────────────────────────────────
_TEXT_KEYS = ("text", "content", "message", "body", "raw_text")


def _draft_from_item(item: object, index: int, *, note: str = "由 JSON 导入") -> Draft:
    """一条 JSON 项 → 草稿。字符串直接用；对象里找正文键。"""
    if isinstance(item, str):
        if not item.strip():
            raise ServiceError(f"JSON 第 {index} 项是空字符串。")
        return Draft(text=item, channel=Channel.file, note=note)
    if not isinstance(item, dict):
        raise ServiceError(f"JSON 第 {index} 项既不是字符串也不是对象，无法解析。")

    text = ""
    for key in _TEXT_KEYS:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            text = value
            break
    if not text:
        raise ServiceError(
            f"JSON 第 {index} 项缺少正文（可用字段：{'/'.join(_TEXT_KEYS)}）。"
        )
    return Draft(
        text=text,
        title=str(item.get("title") or "")[:120],
        sender=str(item.get("sender") or item.get("from") or "")[:60],
        channel=Channel.file,
        note=note,
    )


def _drafts_from_json(payload: object) -> list[Draft]:
    if isinstance(payload, dict):
        for key in ("messages", "items", "data"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            payload = [payload]
    if not isinstance(payload, list):
        raise ServiceError("JSON 里没有找到消息数组：期望顶层是数组，或含 messages/items 字段。")
    return [_draft_from_item(item, index) for index, item in enumerate(payload, start=1)]


def _drafts_from_jsonl(text: str) -> list[Draft]:
    """每行一个 JSON。空行与 `#` 注释跳过；某一行坏了要说清是第几行。"""
    drafts: list[Draft] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ServiceError(
                f"JSONL 第 {number} 行不是合法 JSON（第 {exc.colno} 列）：{exc.msg}"
            ) from exc
        drafts.append(_draft_from_item(item, number, note="由 JSONL 导入"))
    if not drafts:
        raise ServiceError("JSONL 里没有非空行。")
    return drafts


# ── CSV / TSV ─────────────────────────────────────────────────────────
_HEADER_WORDS = ("text", "content", "message", "消息", "正文", "内容")


def _sniff_delimiter(text: str) -> str:
    """在 , ; tab 之间猜一个。猜不出就按逗号——比按错分隔符把整行当正文好。"""
    sample = "\n".join(text.splitlines()[:5])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","


def _drafts_from_csv(text: str, *, delimiter: str | None = None) -> list[Draft]:
    delim = delimiter or _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ServiceError("CSV 是空的。")

    header = [cell.strip().lower() for cell in rows[0]]
    has_header = any(word in header for word in _HEADER_WORDS)
    body_rows = rows[1:] if has_header else rows

    index = 0
    for position, name in enumerate(header):
        if name in _HEADER_WORDS:
            index = position
            break

    drafts: list[Draft] = []
    for row in body_rows:
        if len(row) <= index:
            continue
        cell = " ".join(row[index].split())
        if cell:
            drafts.append(Draft(text=cell, channel=Channel.file, note="由 CSV 导入"))
    if not drafts:
        raise ServiceError(
            f"CSV 里没有取出任何正文：分隔符识别为「{delim}」，"
            f"表头是 {'、'.join(header) or '（空）'}。"
            "请确认有一列叫 text / content / 消息 / 正文。"
        )
    return drafts


# ── Markdown / HTML ───────────────────────────────────────────────────
def _strip_front_matter(text: str) -> tuple[str, str]:
    """剥掉 YAML front matter，顺手把 title 取出来当消息标题。"""
    match = _FRONT_MATTER.match(text)
    if match is None:
        return text, ""
    title = ""
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        if key.strip().lower() in ("title", "标题") and value.strip():
            title = value.strip().strip('"').strip("'")[:120]
            break
    return text[match.end() :], title


def _html_to_text(text: str) -> str:
    """只做"去标签"这一件事：不解析 DOM、不执行脚本、不跟随链接。"""
    cleaned = _SCRIPT_STYLE.sub(" ", text)
    cleaned = _BREAKS.sub("\n", cleaned)
    cleaned = _TAGS.sub("", cleaned)
    cleaned = html_module.unescape(cleaned)
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line).strip()


# ── 入口 ──────────────────────────────────────────────────────────────
def parse_upload(filename: str, data: bytes) -> list[Draft]:
    """按扩展名解析上传文件。认不出的扩展名按纯文本读。"""
    if len(data) > MAX_BYTES:
        raise ServiceError(
            f"文件超过 {MAX_BYTES // 1024 // 1024} MB。请拆成几个文件，或先精简内容再导入。"
        )

    text = _normalize_newlines(_decode(filename, data))
    if not text.strip():
        raise ServiceError("文件是空的。")

    suffix = Path(filename).suffix.lower()
    if suffix == ".json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ServiceError(
                f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列附近有语法错误。"
            ) from exc
        drafts = _drafts_from_json(payload)
    elif suffix in {".jsonl", ".ndjson"}:
        drafts = _drafts_from_jsonl(text)
    elif suffix in {".csv", ".tsv"}:
        drafts = _drafts_from_csv(text, delimiter="\t" if suffix == ".tsv" else None)
    elif suffix in {".html", ".htm"}:
        body = _html_to_text(text)
        if not body:
            raise ServiceError("HTML 里没有提取到正文（只剩标签或脚本）。")
        drafts = [Draft(text=body, channel=Channel.file, note="由 HTML 导入（已去除标签）")]
    elif suffix in {".md", ".markdown"}:
        body, title = _strip_front_matter(text)
        if not body.strip():
            raise ServiceError("Markdown 去掉 front matter 后没有正文。")
        drafts = [
            Draft(
                text=body.strip(),
                title=title,
                channel=Channel.file,
                note=f"来自文件 {filename}",
            )
        ]
    else:
        drafts = [Draft(text=text.strip(), channel=Channel.file, note=f"来自文件 {filename}")]

    if not drafts:
        raise ServiceError("文件里没有解析出任何消息。")
    return _guard(drafts)


def _guard(drafts: Sequence[Draft]) -> list[Draft]:
    if len(drafts) > MAX_MESSAGES_PER_IMPORT:
        raise ServiceError(
            f"一次最多导入 {MAX_MESSAGES_PER_IMPORT} 条消息，这次有 {len(drafts)} 条。请分批导入。"
        )
    for index, draft in enumerate(drafts, start=1):
        if not draft.text.strip():
            raise ServiceError(f"第 {index} 条消息正文为空。")
        if len(draft.text) > MAX_TEXT:
            raise ServiceError(
                f"第 {index} 条消息超过 {MAX_TEXT} 字。请拆成几条再导入——"
                "单条太长时模型会漏掉后半段。"
            )
    return list(drafts)


def build_messages(drafts: Iterable[Draft]) -> list[Message]:
    """草稿 → 可直接入库的消息（分配 id 与时间，统一 imported 状态）。"""
    now = utcnow()
    messages: list[Message] = []
    for draft in drafts:
        text = draft.text.strip()
        if not text:
            continue
        messages.append(
            Message(
                id=new_id("message"),
                title=(draft.title or guess_title(text))[:120],
                channel=draft.channel,
                sender=draft.sender[:60],
                sent_at=draft.sent_at,
                raw_text=text,
                note=draft.note,
                status=MessageStatus.imported,
                created_at=now,
            )
        )
    return messages


def import_messages(repo: Repository, drafts: Iterable[Draft]) -> list[Message]:
    messages = build_messages(drafts)
    if not messages:
        raise ServiceError("没有可导入的内容。")
    repo.add_messages(messages)
    return messages
