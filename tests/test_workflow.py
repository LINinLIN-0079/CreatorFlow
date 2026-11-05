"""工作流校验的回归测试。

目前只覆盖 F-09：视频口播稿的 `shot_no` 由模型自由填写，
写成 null / 中文描述时旧代码会 `int(None)` 抛 TypeError。
TypeError 不是 ValueError，会绕过 LLM 客户端的修复重试直接冒到 UI，
也不会留下 prompt_run 失败记录。现在要求转成可读的 ValueError。
"""

from __future__ import annotations

import pytest

from core.enums import ContentType
from core.llm_io import ContentOut
from core.workflow import check_content_detail


def _video_copy(shot_nos: list) -> ContentOut:
    """4 段口播稿：每段台词 ≥20 字、正文 ≥200 字，只让 shot_no 成为差异点。"""
    segments = [
        {
            "no": index,
            "speech": f"第{index}段口播：这一段台词写得足够长，可以直接念出来给观众听。",
            "duration_s": 8,
            "shot_no": shot_no,
        }
        for index, shot_no in enumerate(shot_nos, start=1)
    ]
    return ContentOut(
        title="测试口播文案",
        body="这是一段用于测试的口播文案正文。" * 20,
        structured_sections={"segments": segments},
        claims=[],
    )


def test_shot_no为null时抛可读的ValueError而非TypeError() -> None:
    """F-09：None 曾被 `int(None)` 弄成 TypeError，绕过修复重试。"""
    with pytest.raises(ValueError) as excinfo:
        check_content_detail(_video_copy([None, 2, 3, 4]), ContentType.video_copy, expected_shots=4)

    message = str(excinfo.value)
    assert "第 1 段" in message, message
    assert "shot_no" in message, message
    # 关键回归点：不能再是 TypeError
    assert not isinstance(excinfo.value, TypeError)


def test_shot_no写成中文时抛可读的ValueError() -> None:
    with pytest.raises(ValueError) as excinfo:
        check_content_detail(
            _video_copy([1, "第三镜", 3, 4]), ContentType.video_copy, expected_shots=4
        )

    message = str(excinfo.value)
    assert "第 2 段" in message, message
    assert "第三镜" in message, message


def test_shot_no合法时校验通过() -> None:
    """护栏：安全转换不能把原本合法的镜号判错。"""
    check_content_detail(_video_copy([1, 2, 3, 4]), ContentType.video_copy, expected_shots=4)
