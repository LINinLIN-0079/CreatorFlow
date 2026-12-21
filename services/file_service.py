"""读「表格与文档」类文件：Excel(.xlsx)、Word(.docx)。

为什么不用 openpyxl / python-docx：这两种格式本质就是 zip 里装着 XML，
标准库的 `zipfile` + `ElementTree` 足以读出单元格与段落。项目对外承诺
"运行时只有三个依赖"，为读两个文件格式再加两个包不值得。

读不出文字就明确报错，不返回半截内容——导入错了，后面每一步都在错的数据上做。
图片不在这里处理：图片没有"文字层"，得先过视觉模型（services/vision_service.py）。
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from services.errors import ServiceError

OFFICE_SUFFIXES = frozenset({".xlsx", ".docx"})
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})

# 认得出来但读不了的格式：给出"该另存成什么"比"不支持"有用。
_UNREADABLE: dict[str, str] = {
    ".xls": "旧版 Excel（.xls）",
    ".doc": "旧版 Word（.doc）",
    ".ppt": "旧版 PowerPoint（.ppt）",
    ".pptx": "PowerPoint（.pptx）",
    ".pdf": "PDF",
}

_XLSX = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# 单元格上限：一张几万行的导出表塞进一条"消息"，模型也读不完。
MAX_CELLS = 3000


@dataclass(frozen=True)
class Document:
    """解析结果。`text` 直接当一条消息的正文。"""

    text: str
    kind: str
    note: str


def suffix_of(filename: str) -> str:
    return Path(filename).suffix.lower()


def is_office(filename: str) -> bool:
    return suffix_of(filename) in OFFICE_SUFFIXES


def is_image(filename: str) -> bool:
    return suffix_of(filename) in IMAGE_SUFFIXES


def kind_label(filename: str) -> str:
    return {"xlsx": "Excel 表格", "docx": "Word 文档"}.get(suffix_of(filename).lstrip("."), "文档")


def read_document(filename: str, data: bytes) -> Document:
    """把 .xlsx / .docx 读成纯文本。其它扩展名一律报错。"""
    suffix = suffix_of(filename)
    if suffix not in OFFICE_SUFFIXES:
        hint = _UNREADABLE.get(suffix)
        if hint:
            raise ServiceError(
                f"{hint} 读不了。Excel 请另存为 .xlsx，Word 请另存为 .docx，"
                "或者把内容复制出来用「粘贴」导入。"
            )
        raise ServiceError(f"不认识的文件类型：{suffix or '（无扩展名）'}。")

    if not data:
        raise ServiceError("文件是空的。")

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ServiceError(
            f"{filename} 不是有效的 Office 文档（zip 头损坏）。"
            "如果是加密文件，请先去掉密码再导入。"
        ) from exc

    with archive:
        text = _xlsx_text(archive) if suffix == ".xlsx" else _docx_text(archive)

    cleaned = text.strip()
    if not cleaned:
        raise ServiceError(
            f"{filename} 里没有读到文字。"
            "如果整页都是图片或图表，请截图后用「图片识别」导入。"
        )
    return Document(text=cleaned, kind=suffix.lstrip("."), note=f"由{kind_label(filename)}解析")


# ── Excel ────────────────────────────────────────────────────────────
def _xlsx_text(archive: zipfile.ZipFile) -> str:
    shared = _shared_strings(archive)
    sheets = _sheet_targets(archive) or [
        (name, Path(name).stem) for name in sorted(archive.namelist()) if name.startswith("xl/worksheets/")
    ]
    if not sheets:
        raise ServiceError("Excel 里没有工作表。")

    chunks: list[str] = []
    cells = 0
    for target, title in sheets:
        try:
            sheet = ET.fromstring(archive.read(target))
        except KeyError:
            continue
        rows: list[str] = []
        for row in sheet.iter(f"{_XLSX}row"):
            values = _row_values(row, shared)
            if not any(value.strip() for value in values):
                continue
            rows.append("\t".join(values))
            cells += len(values)
            if cells >= MAX_CELLS:
                break
        if rows:
            chunks.append(f"【工作表：{title}】\n" + "\n".join(rows))
        if cells >= MAX_CELLS:
            chunks.append(f"（表格超过 {MAX_CELLS} 个单元格，后面的没有读入。）")
            break
    return "\n\n".join(chunks)


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        raw = archive.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    return ["".join(node.text or "" for node in item.iter(f"{_XLSX}t")) for item in root]


def _sheet_targets(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    """按工作簿里的顺序列出 (zip 内路径, 工作表名)。"""
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels_raw = archive.read("xl/_rels/workbook.xml.rels")
    except (KeyError, ET.ParseError):
        return []

    rels = {
        rel.get("Id", ""): rel.get("Target", "")
        for rel in ET.fromstring(rels_raw).findall(f"{_PKG_REL}Relationship")
    }
    targets: list[tuple[str, str]] = []
    holder = workbook.find(f"{_XLSX}sheets")
    if holder is None:
        return []
    for sheet in holder:
        target = rels.get(sheet.get(f"{_OFFICE_REL}id", ""), "")
        if not target:
            continue
        targets.append((_normalize_target(target), sheet.get("name", "Sheet")))
    return targets


def _normalize_target(target: str) -> str:
    cleaned = target.lstrip("/")
    if cleaned.startswith("xl/"):
        return cleaned
    return "xl/" + cleaned.removeprefix("./").removeprefix("xl/")


def _row_values(row: ET.Element, shared: list[str]) -> list[str]:
    values: list[str] = []
    for cell in row:
        if cell.tag != f"{_XLSX}c":
            continue
        index = _column_index(cell.get("r", ""))
        while len(values) < index:
            values.append("")
        values.append(_cell_text(cell, shared))
    return values


def _column_index(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref.upper())
    if letters is None:
        return 0
    index = 0
    for char in letters.group(1):
        index = index * 26 + (ord(char) - 64)
    return max(0, index - 1)


def _cell_text(cell: ET.Element, shared: list[str]) -> str:
    kind = cell.get("t", "")
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(f"{_XLSX}t"))
    value = cell.find(f"{_XLSX}v")
    if value is None or value.text is None:
        return ""
    if kind == "s":
        try:
            position = int(value.text)
        except ValueError:
            return ""
        return shared[position] if 0 <= position < len(shared) else ""
    if kind == "b":
        return "是" if value.text.strip() == "1" else "否"
    return value.text


# ── Word ─────────────────────────────────────────────────────────────
def _docx_text(archive: zipfile.ZipFile) -> str:
    try:
        root = ET.fromstring(archive.read("word/document.xml"))
    except KeyError as exc:
        raise ServiceError("Word 文档里没有正文（word/document.xml 缺失）。") from exc
    body = root.find(f"{_WORD}body")
    if body is None:
        return ""
    chunks: list[str] = []
    _walk_word(body, chunks)
    text = "".join(chunks)
    text = text.replace(" | \n", "\n")
    return re.sub(r"\n{3,}", "\n\n", text)


def _walk_word(node: ET.Element, chunks: list[str]) -> None:
    tag = node.tag
    if tag == f"{_WORD}t":
        chunks.append(node.text or "")
        return
    if tag == f"{_WORD}tab":
        chunks.append("\t")
        return
    if tag in (f"{_WORD}br", f"{_WORD}cr"):
        chunks.append("\n")
        return
    if tag == f"{_WORD}tc":
        cell_chunks: list[str] = []
        for child in node:
            _walk_word(child, cell_chunks)
        cell = " ".join("".join(cell_chunks).split())
        if cell:
            chunks.append(cell + " | ")
        return
    if tag in (f"{_WORD}tr", f"{_WORD}p"):
        for child in node:
            _walk_word(child, chunks)
        chunks.append("\n")
        return
    for child in node:
        _walk_word(child, chunks)
