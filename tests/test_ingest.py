"""导入解析：文件格式与边界。

原则：能解析的解析，不能解析的**说清楚为什么**——不猜字段、不吞空行，
否则错的数据会一路错到导出。

这一组是按"真实文件"写的，不是按函数签名写的：
GBK 的 CSV、带 front matter 的 md、每行一个 JSON 的导出、xlsx 误上传，
都是用户手上真会出现的形状。
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from core.enums import Channel
from services.errors import ServiceError
from services.ingest_service import MAX_BYTES, import_messages, parse_upload, split_lines


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/workbook.xml", "<xml/>")
    return buffer.getvalue()


def test_split_lines_drops_blank_and_collapses_space():
    lines = split_lines("第一行\n\n  第二行   有空格  \n")
    assert lines == ["第一行", "第二行 有空格"]


def test_parse_txt_as_single_message():
    drafts = parse_upload("note.txt", "第一段\n第二段".encode())
    assert len(drafts) == 1
    assert drafts[0].channel is Channel.file


def test_crlf_is_normalized():
    drafts = parse_upload("m.txt", "第一行\r\n第二行\r\n".encode())
    assert "\r" not in drafts[0].text
    assert drafts[0].text == "第一行\n第二行"


def test_utf8_bom_is_stripped():
    drafts = parse_upload("m.txt", "\ufeff带 BOM 的正文".encode("utf-8"))
    assert drafts[0].text == "带 BOM 的正文"


def test_gbk_file_is_decoded():
    """Windows 记事本默认 GBK；以前这里直接拒绝，用户只能先去转码。"""
    drafts = parse_upload("m.txt", "云水镇文旅项目推进会。".encode("gbk"))
    assert "云水镇文旅项目推进会" in drafts[0].text


def test_utf16_file_is_decoded():
    drafts = parse_upload("m.txt", "带 BOM 的 UTF-16 文本".encode("utf-16"))
    assert drafts[0].text == "带 BOM 的 UTF-16 文本"


def test_json_array_of_objects():
    payload = [{"text": "消息一", "title": "标题一"}, {"content": "消息二"}]
    drafts = parse_upload("m.json", json.dumps(payload).encode())
    assert [draft.text for draft in drafts] == ["消息一", "消息二"]
    assert drafts[0].title == "标题一"


def test_json_messages_field():
    drafts = parse_upload("m.json", json.dumps({"messages": ["消息一", "消息二"]}).encode())
    assert len(drafts) == 2


def test_json_item_without_text_raises():
    with pytest.raises(ServiceError):
        parse_upload("m.json", json.dumps([{"foo": "bar"}]).encode())


def test_json_syntax_error_points_at_line():
    with pytest.raises(ServiceError) as exc:
        parse_upload("m.json", b'{"messages": [}')
    assert "第 1 行" in str(exc.value)


def test_jsonl_parses_each_line():
    raw = "\n".join(
        [
            json.dumps({"text": "第一行", "title": "T1"}, ensure_ascii=False),
            "",
            "# 注释行会被跳过",
            json.dumps("第二行", ensure_ascii=False),
        ]
    )
    drafts = parse_upload("export.jsonl", raw.encode())
    assert [draft.text for draft in drafts] == ["第一行", "第二行"]
    assert drafts[0].title == "T1"


def test_jsonl_broken_line_reports_number():
    raw = '{"text": "ok"}\n{不是 JSON}\n'
    with pytest.raises(ServiceError) as exc:
        parse_upload("export.jsonl", raw.encode())
    assert "第 2 行" in str(exc.value)


def test_ndjson_supported():
    drafts = parse_upload("m.ndjson", json.dumps({"text": "一行"}).encode())
    assert drafts[0].text == "一行"


def test_csv_with_header():
    raw = "title,text\n标题,正文内容\n,第二条\n"
    drafts = parse_upload("m.csv", raw.encode())
    assert [draft.text for draft in drafts] == ["正文内容", "第二条"]


def test_csv_without_header():
    drafts = parse_upload("m.csv", "第一行正文\n第二行正文\n".encode())
    assert [draft.text for draft in drafts] == ["第一行正文", "第二行正文"]


def test_csv_with_quoted_comma_and_newline():
    raw = 'text\n"含逗号的正文，第一行\n第二行"\n'
    drafts = parse_upload("m.csv", raw.encode())
    assert drafts[0].text == "含逗号的正文，第一行 第二行"


def test_csv_semicolon_delimiter_is_sniffed():
    raw = "title;text\n标题;分号正文\n"
    drafts = parse_upload("m.csv", raw.encode())
    assert drafts[0].text == "分号正文"


def test_tsv_uses_tab():
    raw = "title\ttext\n标题\t制表符正文\n"
    drafts = parse_upload("m.tsv", raw.encode())
    assert drafts[0].text == "制表符正文"


def test_gbk_csv_is_decoded():
    raw = "text\n中文正文\n".encode("gbk")
    drafts = parse_upload("m.csv", raw)
    assert drafts[0].text == "中文正文"


def test_markdown_front_matter_is_stripped_and_title_used():
    raw = "---\ntitle: 推进会纪要\nlayout: post\n---\n正文开始。"
    drafts = parse_upload("m.md", raw.encode())
    assert drafts[0].text == "正文开始。"
    assert drafts[0].title == "推进会纪要"


def test_html_tags_are_removed():
    raw = (
        "<html><head><style>p{color:red}</style><script>alert(1)</script></head>"
        "<body><h1>标题</h1><p>第一段</p><p>第二段 &amp; 更多</p></body></html>"
    )
    drafts = parse_upload("page.html", raw.encode())
    text = drafts[0].text
    assert "标题" in text and "第一段" in text
    assert "<" not in text and "alert(1)" not in text and "color:red" not in text
    assert "&" in text  # 实体被还原


def test_binary_office_file_is_rejected_with_advice():
    with pytest.raises(ServiceError) as exc:
        parse_upload("表.xlsx", _zip_bytes())
    message = str(exc.value)
    assert "Office" in message or "压缩包" in message
    assert "csv" in message.lower()


def test_pdf_is_rejected():
    with pytest.raises(ServiceError) as exc:
        parse_upload("a.pdf", b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    assert "PDF" in str(exc.value)


def test_unknown_extension_falls_back_to_text():
    drafts = parse_upload("access.log", "日志一行\n日志二行\n".encode())
    assert len(drafts) == 1
    assert "日志一行" in drafts[0].text


def test_empty_file_raises():
    with pytest.raises(ServiceError):
        parse_upload("m.txt", b"   \n")


def test_oversize_file_is_rejected_before_decoding():
    with pytest.raises(ServiceError) as exc:
        parse_upload("big.txt", b"a" * (MAX_BYTES + 1))
    assert "MB" in str(exc.value)


def test_too_many_messages_is_rejected():
    payload = [{"text": f"第{i}条"} for i in range(201)]
    with pytest.raises(ServiceError) as exc:
        parse_upload("m.json", json.dumps(payload).encode())
    assert "200" in str(exc.value)


def test_single_message_too_long_is_rejected():
    with pytest.raises(ServiceError) as exc:
        parse_upload("m.txt", ("字" * 100_001).encode())
    assert "100000" in str(exc.value)


def test_import_assigns_ids_and_status(repo):
    messages = import_messages(repo, [parse_upload("a.txt", "内容".encode())[0]])
    assert messages[0].id.startswith("msg_")
    assert repo.count_messages() == 1
