"""Markdown → DOCX（比赛材料用）。

只支持材料里实际用到的子集：标题 1–4 级、段落、无序/有序列表、表格、
引用块、围栏代码、水平线，以及行内 **加粗** / `代码` / [文字](链接)。
不作通用转换器使用——样式固定为国标申报书常见版式。

用法：
    uv run --with python-docx python scripts/md_to_docx.py docs/deliverables/ai-usage.md
    uv run --with python-docx python scripts/md_to_docx.py a.md -o out.docx --school 山东传媒职业学院
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parents[1]

CJK_FONT = "微软雅黑"
CODE_FONT = "Consolas"
GREY = RGBColor(0x59, 0x59, 0x59)
INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\[[^\]]+\]\([^)]+\))")


def _set_cjk(run, font: str = CJK_FONT) -> None:
    run.font.name = font
    run._element.rPr.rFonts.set(qn("w:eastAsia"), font)  # type: ignore[union-attr]


def _add_inline(par, text: str) -> None:
    """把一行内的 **粗体** / `代码` / [文字](链接) 拆成多个 run。"""
    for token in INLINE_RE.split(text):
        if not token:
            continue
        if token.startswith("**") and token.endswith("**") and len(token) > 4:
            run = par.add_run(token[2:-2])
            run.bold = True
            _set_cjk(run)
        elif token.startswith("`") and token.endswith("`") and len(token) > 2:
            run = par.add_run(token[1:-1])
            run.font.name = CODE_FONT
            run.font.size = Pt(9.5)
        elif token.startswith("[") and "](" in token and token.endswith(")"):
            label, url = token[1:-1].split("](", 1)
            run = par.add_run(f"{label}（{url}）" if not url.startswith("#") else label)
            run.underline = True
            _set_cjk(run)
        else:
            run = par.add_run(token)
            _set_cjk(run)


def _style_doc(doc: Document, *, school: str, footer: bool) -> None:
    normal = doc.styles["Normal"]
    normal.font.name = CJK_FONT
    normal.font.size = Pt(10.5)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)  # type: ignore[union-attr]
    normal.paragraph_format.line_spacing = 1.45
    normal.paragraph_format.space_after = Pt(4)

    for name, size in (("Heading 1", 18), ("Heading 2", 14), ("Heading 3", 12), ("Heading 4", 11)):
        st = doc.styles[name]
        st.font.name = CJK_FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = RGBColor(0x1F, 0x1F, 0x1F)
        st._element.rPr.rFonts.set(qn("w:eastAsia"), CJK_FONT)  # type: ignore[union-attr]
        st.paragraph_format.space_before = Pt(12 if size >= 14 else 8)
        st.paragraph_format.space_after = Pt(6)

    for section in doc.sections:
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.left_margin = Cm(2.4)
        section.right_margin = Cm(2.4)
        if footer:
            par = section.footer.paragraphs[0]
            par.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = par.add_run(f"{school} · 赛道三 · CreatorFlow")
            run.font.size = Pt(8)
            run.font.color.rgb = GREY
            _set_cjk(run)


def _flush_table(doc: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    body = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c.strip() or "---") for c in r)]
    if not body:
        return
    cols = max(len(r) for r in body)
    table = doc.add_table(rows=0, cols=cols)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, cells in enumerate(body):
        row = table.add_row().cells
        for j in range(cols):
            text = cells[j].strip() if j < len(cells) else ""
            par = row[j].paragraphs[0]
            par.paragraph_format.space_after = Pt(2)
            _add_inline(par, text)
            for run in par.runs:
                run.font.size = Pt(9)
                if i == 0:
                    run.bold = True
            if i == 0:
                par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    doc.add_paragraph()


def md_to_docx(md_path: Path, out_path: Path, *, school: str, footer: bool) -> Path:
    doc = Document()
    _style_doc(doc, school=school, footer=footer)

    lines = md_path.read_text(encoding="utf-8").splitlines()
    i, n = 0, len(lines)
    in_code = False
    code_buf: list[str] = []
    table_buf: list[list[str]] = []

    def flush_table() -> None:
        nonlocal table_buf
        if table_buf:
            _flush_table(doc, table_buf)
            table_buf = []

    def flush_code() -> None:
        nonlocal code_buf
        if code_buf:
            par = doc.add_paragraph()
            par.paragraph_format.left_indent = Cm(0.4)
            par.paragraph_format.space_after = Pt(8)
            for k, code_line in enumerate(code_buf):
                run = par.add_run(code_line + ("\n" if k < len(code_buf) - 1 else ""))
                run.font.name = CODE_FONT
                run.font.size = Pt(8.5)
            code_buf = []

    while i < n:
        raw = lines[i]
        line = raw.rstrip()

        if line.startswith("```"):
            if in_code:
                in_code = False
                flush_code()
            else:
                flush_table()
                in_code = True
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue

        if line.startswith("|") and line.count("|") >= 2:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            table_buf.append(cells)
            i += 1
            continue
        flush_table()

        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            i += 1
            continue

        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            doc.add_heading(m.group(2).strip(), level=level)
            i += 1
            continue

        if stripped.startswith(">"):
            par = doc.add_paragraph(style="Quote")
            par.paragraph_format.left_indent = Cm(0.5)
            _add_inline(par, stripped.lstrip("> ").strip())
            for run in par.runs:
                run.font.color.rgb = GREY
                run.font.size = Pt(9.5)
            i += 1
            continue

        m = re.match(r"^(\s*)[-*+]\s+(.*)$", raw)
        if m:
            par = doc.add_paragraph(style="List Bullet")
            _add_inline(par, m.group(2).strip())
            if m.group(1):
                par.paragraph_format.left_indent = Cm(0.75 + 0.5 * (len(m.group(1)) // 2))
            i += 1
            continue

        m = re.match(r"^(\s*)\d+[.)]\s+(.*)$", raw)
        if m:
            par = doc.add_paragraph(style="List Number")
            _add_inline(par, m.group(2).strip())
            i += 1
            continue

        par = doc.add_paragraph()
        _add_inline(par, stripped)
        i += 1

    flush_table()
    flush_code()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Markdown → DOCX（比赛材料版式）")
    ap.add_argument("md", type=Path, help="输入 .md")
    ap.add_argument("-o", "--out", type=Path, default=None, help="输出 .docx")
    ap.add_argument("--school", default="山东传媒职业学院", help="页脚学校名")
    ap.add_argument("--no-footer", action="store_true", help="不要页脚")
    args = ap.parse_args(argv)

    md = args.md if args.md.is_absolute() else (ROOT / args.md)
    if not md.exists():
        print(f"找不到 {md}", file=sys.stderr)
        return 1
    out = args.out or (ROOT / "docs" / "deliverables" / "dist" / (md.stem + ".docx"))
    if not out.is_absolute():
        out = ROOT / out
    path = md_to_docx(md, out, school=args.school, footer=not args.no_footer)
    print(f"OK {path}  ({path.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
