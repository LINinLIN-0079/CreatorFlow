"""识别能力自测：把 Excel / Word / 图片读成文字，再跑一次真实提取。

用途是"看看它对不同文件的识别能力"，不是给界面用的功能入口。

用法（密钥只走环境变量，不写进任何文件）：

    $env:CREATORFLOW_LLM_PROVIDER = "deepseek"
    $env:CREATORFLOW_LLM_BASE_URL = "https://api.deepseek.com"
    $env:CREATORFLOW_LLM_MODEL    = "deepseek-flash"
    $env:CREATORFLOW_VISION_MODEL = "deepseek-flash"
    $env:CREATORFLOW_LLM_API_KEY  = "sk-..."
    .\\.venv\\Scripts\\python.exe scripts\\recognize_files.py 文件1.xlsx 照片.png

不给参数时，先在临时目录生成三个样例文件（xlsx / docx / png）再跑。
识别结果会写进临时数据库，不碰 data/ 里的真实数据。
"""

from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import load_settings  # noqa: E402
from core.enums import Channel, ENTITY_LABEL, RELATION_LABEL  # noqa: E402
from core.schemas import Message, MessageStatus  # noqa: E402
from core.ids import new_id, utcnow  # noqa: E402
from services import extract_service, file_service, ingest_service, vision_service  # noqa: E402
from services.errors import ServiceError  # noqa: E402
from services.llm_factory import build_llm  # noqa: E402
from storage.repository import Repository  # noqa: E402

SHEET_ROWS = [
    ("日期", "人物", "事项", "金额"),
    ("2026-11-20", "林岚", "与云海科技签下年度框架协议", "120000"),
    ("2026-11-21", "周叙", "内部评审会推迟到周三", "0"),
    ("2026-11-22", "林岚", "把合同附件发给财务陈曦", "0"),
    ("2026-11-24", "陈曦", "确认开票信息，纳税人识别号待补", "0"),
]

DOC_PARAGRAPHS = [
    "项目周报（2026 年第 48 周）",
    "本周围绕「晨雾计划」做联调，负责人林岚。周四下午与云海科技的李砚开了半小时会，",
    "确认接口版本从 v2 升到 v3，联调环境放在苏州机房。",
    "风险：财务侧的陈曦还没拿到开票信息，合同附件在等。",
    "下周计划：周三之前把 v3 接口跑通，周五出验收报告初稿。",
]


def build_xlsx(path: Path) -> None:
    """手写一个最小 xlsx：唯一要求是能被 file_service 读出来。"""
    rows = []
    for r, row in enumerate(SHEET_ROWS, start=1):
        cells = "".join(
            f'<c r="{chr(65 + c)}{r}" t="inlineStr"><is><t>{value}</t></is></c>'
            for c, value in enumerate(row)
        )
        rows.append(f'<row r="{r}">{cells}</row>')

    content = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="会议纪要" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>'
        ),
        "xl/worksheets/sheet1.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(rows)}</sheetData></worksheet>"
        ),
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, body in content.items():
            archive.writestr(name, body)


def build_docx(path: Path) -> None:
    paragraphs = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in DOC_PARAGRAPHS
    )
    table = (
        "<w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>负责人</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>林岚</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:p><w:r><w:t>合作方</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>云海科技（对接人李砚）</w:t></w:r></w:p></w:tc></w:tr>"
        "</w:tbl>"
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{paragraphs}{table}</w:body></w:document>"
    )
    content = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": document,
    }
    with zipfile.ZipFile(path, "w") as archive:
        for name, body in content.items():
            archive.writestr(name, body)


def build_png(path: Path) -> None:
    """画一张像截图一样的表：白底、表格线、中文。"""
    from PIL import Image, ImageDraw, ImageFont

    font_path = next(
        (item for item in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf") if Path(item).exists()),
        None,
    )
    if font_path is None:
        raise SystemExit("找不到中文字体，跳过图片样例。")
    font = ImageFont.truetype(font_path, 20)
    title_font = ImageFont.truetype(font_path, 26)

    rows = SHEET_ROWS
    col_x = [30, 160, 260, 560]
    row_h, top = 44, 76
    width = 720
    height = top + row_h * len(rows) + 30

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 22), "晨雾计划 · 本周沟通记录", fill=(20, 20, 20), font=title_font)
    for index in range(len(rows) + 1):
        y = top + index * row_h
        draw.line([(20, y), (width - 20, y)], fill=(190, 190, 190), width=1)
    for x in col_x + [width - 20]:
        draw.line([(x, top), (x, top + row_h * len(rows))], fill=(190, 190, 190), width=1)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            draw.text((col_x[c] + 8, top + r * row_h + 11), value, fill=(30, 30, 30), font=font)
    image.save(path)


def build_chat_jpg(path: Path) -> None:
    """画一张聊天截图：气泡、头像、时间戳——和表格完全不同的版式。"""
    from PIL import Image, ImageDraw, ImageFont

    font_path = next(
        (item for item in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf") if Path(item).exists()),
        None,
    )
    if font_path is None:
        raise SystemExit("找不到中文字体，跳过聊天截图样例。")
    font = ImageFont.truetype(font_path, 18)
    small = ImageFont.truetype(font_path, 14)

    bubbles = [
        ("周叙", "晨雾计划的 v3 接口今天能联调吗？", (255, 255, 255), (30, 30, 30)),
        ("林岚", "可以，苏州机房的环境已经就绪，下午两点开始。", (149, 236, 105), (20, 20, 20)),
        ("周叙", "好，我把李砚也拉进来，他是云海科技那边的对接人。", (255, 255, 255), (30, 30, 30)),
        ("林岚", "记得让陈曦把开票信息发我，合同附件还差这个。", (149, 236, 105), (20, 20, 20)),
        ("周叙", "最晚周五，验收报告初稿也跟着一起出。", (255, 255, 255), (30, 30, 30)),
    ]

    width = 640
    padding, avatar, gap = 16, 40, 14
    heights = []
    for _, text, _, _ in bubbles:
        lines = textwrap.wrap(text, width=22) or [""]
        heights.append(max(avatar, len(lines) * 26 + 20))
    height = padding * 2 + 46 + sum(heights) + gap * len(bubbles)

    image = Image.new("RGB", (width, height), (237, 237, 237))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width, 40], fill=(60, 60, 60))
    draw.text((width // 2 - 46, 10), "晨雾计划群聊", fill=(255, 255, 255), font=font)

    y = 40 + padding
    for (speaker, text, bubble, ink), block_h in zip(bubbles, heights):
        mine = bubble == (149, 236, 105)
        draw.ellipse(
            [padding if not mine else width - padding - avatar, y,
             (padding if not mine else width - padding - avatar) + avatar, y + avatar],
            fill=(150, 180, 210) if not mine else (200, 190, 160),
        )
        lines = textwrap.wrap(text, width=22) or [""]
        text_w = max(int(draw.textlength(line, font=font)) for line in lines)
        box_w = min(text_w + 24, width - avatar - padding * 3)
        x = padding + avatar + 10 if not mine else width - padding - avatar - 10 - box_w
        draw.rounded_rectangle([x, y, x + box_w, y + block_h], radius=8, fill=bubble)
        draw.text((x + 12, y - 2), speaker, fill=(110, 110, 110), font=small)
        for index, line in enumerate(lines):
            draw.text((x + 12, y + 16 + index * 26), line, fill=ink, font=font)
        y += block_h + gap
    image.save(path, quality=88)


def recognize(settings, path: Path) -> tuple[str, str]:
    """返回 (识别方式, 文本)。"""
    data = path.read_bytes()
    if file_service.is_office(path.name):
        document = file_service.read_document(path.name, data)
        return document.note, document.text
    if file_service.is_image(path.name):
        text = vision_service.describe_image(settings, path.name, data)
        return f"图片识别（{settings.effective_vision_model or settings.model}）", text
    drafts = ingest_service.parse_upload(path.name, data)
    return "文本解析", "\n\n".join(draft.text for draft in drafts)


def main(argv: list[str]) -> int:
    report_to: Path | None = None
    files: list[str] = []
    queue = list(argv)
    while queue:
        item = queue.pop(0)
        if item == "--report" and queue:
            report_to = Path(queue.pop(0))
        else:
            files.append(item)

    lines: list[str] = []

    def emit(text: str = "") -> None:
        lines.append(text)
        try:
            print(text)
        except UnicodeEncodeError:  # 控制台是 GBK 时只落文件
            pass

    workdir = Path(tempfile.mkdtemp(prefix="cf-recognize-"))
    samples = {
        "会议纪要.xlsx": build_xlsx,
        "项目周报.docx": build_docx,
        "沟通记录截图.png": build_png,
        "聊天截图.jpg": build_chat_jpg,
    }
    paths: list[Path] = []
    for name, builder in samples.items():
        target = workdir / name
        builder(target)
        paths.append(target)
    paths.extend(Path(arg) for arg in files)

    os.environ.setdefault("CREATORFLOW_DB_PATH", str(workdir / "recognize.db"))
    os.environ.setdefault("CREATORFLOW_EXPORT_DIR", str(workdir / "exports"))
    os.environ.setdefault("CREATORFLOW_LOG_DIR", str(workdir / "logs"))
    settings = load_settings()
    emit(f"模式：{settings.effective_mode}　模型：{settings.model}　视觉：{settings.effective_vision_model}")
    if settings.effective_mode == "mock":
        emit("没有可用的密钥，图片识别会失败；Excel/Word 仍然可以读。")

    repo = Repository(settings.db_path)
    repo.init()
    llm = build_llm(settings)

    for path in paths:
        emit("\n" + "=" * 78)
        emit(f"文件：{path.name}（{path.stat().st_size} 字节）")
        clock = time.monotonic()
        try:
            how, text = recognize(settings, path)
        except ServiceError as exc:
            emit(f"[识别失败] {exc.message_zh}")
            continue
        read_ms = (time.monotonic() - clock) * 1000
        emit(f"[识别方式] {how}　（{read_ms:.0f} ms）")
        body = text.strip()
        emit("[识别文本]")
        emit(textwrap.indent(body[:1200] + ("…" if len(body) > 1200 else ""), "  "))

        message = Message(
            id=new_id("message"),
            title=path.name[:120],
            channel=Channel.file,
            raw_text=body,
            note=how,
            status=MessageStatus.imported,
            created_at=utcnow(),
        )
        repo.add_messages([message])
        clock = time.monotonic()
        try:
            result = extract_service.extract_message(repo, message, llm)
        except ServiceError as exc:
            emit(f"[提取失败] {exc.message_zh}")
            continue
        extract_ms = (time.monotonic() - clock) * 1000
        emit(
            f"[提取结果] {len(result.entities)} 个实体 / {len(result.relations)} 条关系"
            f"　（{extract_ms:.0f} ms）"
        )
        name_by_id = {entity.id: entity.name for entity in result.entities}
        for entity in result.entities:
            emit(f"  - {entity.name}（{ENTITY_LABEL[entity.etype]}）")
        for relation in result.relations:
            emit(
                f"  · {name_by_id.get(relation.from_id, '?')} "
                f"—{RELATION_LABEL[relation.rtype]}→ {name_by_id.get(relation.to_id, '?')}"
            )
    emit(f"\n临时数据：{workdir}")

    if report_to is not None:
        report_to.parent.mkdir(parents=True, exist_ok=True)
        report_to.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
