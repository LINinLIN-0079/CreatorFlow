"""口播长度校验：按"单句"量，不按整段量。

真实反馈（用户连试多次失败）：报错「第 3 个分镜的口播有 25 字，超过单句 18 字的限制」，
但那条 vo 其实是「先别急着下单，包带长度很多人都挑错了，三十秒说清四件事。」——
三个短句，每句都远小于 18 字，完全符合预设的"口播单句 ≤18 字"，却被整段长度判死。

这类误判的代价很高：模型被要求"拆短"，可它本来就写的是短句，只能越改越短，
最后仍不达标 → 用户看到的是"生成经常失败"。
"""

from __future__ import annotations

import re

import pytest

from core.enums import ContentType
from core.workflow import check_content_detail, content_draft_from_out, soften_long_vo
from core.llm_io import ContentOut


def _script_out(*vos: str) -> ContentOut:
    shots = []
    for index, vo in enumerate(vos, start=1):
        start = (index - 1) * 5
        shots.append(
            {
                "no": index,
                "timecode": f"00:{start:02d}-00:{start + 5:02d}",
                "shot_size": "近景",
                "visual": "手部特写推开包装",
                "vo": vo,
                "audio": "轻快钢琴 + 鼓点",
                "on_screen": "尺寸 38cm",
                "duration_s": 5,
            }
        )
    return ContentOut.model_validate(
        {
            "title": "帆布包 60 秒脚本",
            "body": "【钩子声明】反常识钩子。\n【四段分配】…\n【自检结论】…\n" + "正文细节" * 120,
            "structured_sections": {"shots": shots},
            "claims": [],
        }
    )


def test_整段25字但每句都很短应当通过() -> None:
    out = _script_out(
        "先别急着下单，包带长度很多人都挑错了，三十秒说清四件事。",
        "拉开拉链，把14寸笔记本放进去。",
        "凑近看棉布纹理与走线。",
        "翻到里衬，指一下拉链袋。",
        "演示装A4文件。",
        "对比装与不装鼓起的差别。",
        "念价格与退换规则。",
        "引导评论区问尺寸。",
    )

    # 不抛异常即通过（这条在修复前必定失败）
    check_content_detail(out, ContentType.short_video_script)
    draft = content_draft_from_out(
        "prj_0000000000000001",
        1,
        ContentType.short_video_script,
        out,
        strict=True,
    )
    assert len(draft.structured_sections["shots"]) == 8


def test_超长句会被自动拆成短句而不是判失败() -> None:
    """能自动修的就不该让模型重写——这是"生成经常失败"的主因之一。"""
    out = _script_out(
        "先别急着下单",
        "包带长度很多人挑错所以背着不舒服还显得包很大很笨重请一定先量自己的肩宽",
        "凑近看棉布纹理",
        "翻到里衬",
        "演示装A4",
        "对比装与不装",
        "念价格",
        "引导评论",
    )

    # 不抛异常（旧实现这里会失败）
    check_content_detail(out, ContentType.short_video_script)

    softened = soften_long_vo(out)
    vo = softened.structured_sections["shots"][1]["vo"]
    sentences = [s for s in re.split(r"[。！？；;!?，,、]+", vo) if s.strip()]
    assert len(sentences) >= 2
    assert max(len(s) for s in sentences) <= 20
    assert "包带长度很多人挑错" in vo  # 内容没被删，只是加了停顿


def test_整段口播过长会被提示压短() -> None:
    long_vo = "，" .join(["这是一句短话"] * 12) + "。"
    out = _script_out(
        "先别急着下单",
        long_vo,
        "凑近看棉布纹理",
        "翻到里衬",
        "演示装A4",
        "对比装与不装",
        "念价格",
        "引导评论",
    )

    # check_content_detail 故意把 PipelineError 转成 ValueError（这是喂给模型修复重试的通道）
    with pytest.raises(ValueError) as caught:
        check_content_detail(out, ContentType.short_video_script)

    assert "太长" in str(caught.value)
