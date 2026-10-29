"""把失败原因回喂给模型的端到端验证（用户核心要求）。

用户原话（m04247）：「我需要生成失败的时候，将失败原因输出给模型，让其学习，
然后拿到正确的结果」。

这里用假服务端验证闭环：第一次返回"第 2 镜单句 25 字"的脚本，第二次请求的
messages 里必须出现「第 2 个分镜」与「拆成两句」——说明模型真的收到了我们的诊断，
而不只是"格式不对，再试一次"。
"""

from __future__ import annotations

import json

import httpx

from core.enums import ContentType
from core.llm_io import ContentOut
from core.workflow import check_content_detail
from services import mock_llm
from tests.test_llm_client import PROJECT, SOURCES, _chat, _client, _live

BAD_SCRIPT = {
    "title": "帆布包脚本",
    "body": "【钩子声明】反常识。\n【四段分配】…\n【自检结论】…\n" + "细节" * 160,
    "structured_sections": {
        "shots": [
            {"no": 1, "timecode": "00:00-00:05", "shot_size": "近景", "visual": "手部特写",
             "vo": "先别急着下单", "audio": "轻快钢琴", "on_screen": "", "duration_s": 5},
            {"no": 2, "timecode": "00:05-00:10", "shot_size": "特写", "visual": "量肩带",
             "vo": "量一下肩带",
             "audio": "", "on_screen": "", "duration_s": 5},
            {"no": 3, "timecode": "00:10-00:15", "shot_size": "近景", "visual": "翻里衬",
             "vo": "看里衬拉链袋", "audio": "钢琴", "on_screen": "", "duration_s": 5},
            {"no": 4, "timecode": "00:15-00:20", "shot_size": "近景", "visual": "装电脑",
             "vo": "装14寸电脑", "audio": "钢琴", "on_screen": "", "duration_s": 5},
            {"no": 5, "timecode": "00:20-00:25", "shot_size": "中景", "visual": "装A4",
             "vo": "A4文件也放得下", "audio": "鼓点", "on_screen": "", "duration_s": 5},
            {"no": 6, "timecode": "00:25-00:30", "shot_size": "中景", "visual": "对比",
             "vo": "装与不装差很多", "audio": "鼓点", "on_screen": "", "duration_s": 5},
            {"no": 7, "timecode": "00:30-00:35", "shot_size": "近景", "visual": "念价格",
             "vo": "129元免运费", "audio": "钢琴", "on_screen": "", "duration_s": 5},
            {"no": 8, "timecode": "00:35-00:40", "shot_size": "近景", "visual": "引导评论",
             "vo": "评论区问尺寸", "audio": "钢琴", "on_screen": "", "duration_s": 5},
        ]
    },
    "claims": [],
}


def test_失败原因会被原样喂回模型并拿到正确结果(settings) -> None:
    good = mock_llm.content_out(PROJECT, SOURCES, ContentType.short_video_script).model_dump()
    replies = iter(
        [json.dumps(BAD_SCRIPT, ensure_ascii=False), json.dumps(good, ensure_ascii=False)]
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.read().decode("utf-8", "ignore"))
        return _chat(next(replies))

    client = _client(_live(settings), handler)
    result = client.generate_json(
        "video_script",
        out_model=ContentOut,
        project=PROJECT,
        sources=SOURCES,
        idempotency_key="k1",
        content_type=ContentType.short_video_script,
        check=lambda data: check_content_detail(data, ContentType.short_video_script),
    )

    assert [a.status for a in result.attempts] == ["failed", "ok"]
    assert len(seen) == 2, "应该是一次失败 + 一次修复重试"

    repair_prompt = seen[1]
    assert "第 2 个分镜" in repair_prompt, "失败原因必须原样回喂给模型"
    assert "音效" in repair_prompt
    assert "只改被点名的" in repair_prompt
