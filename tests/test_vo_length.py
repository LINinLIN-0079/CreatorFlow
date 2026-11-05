"""F-26：口播长度按"单句"判，界面与流水线共用同一把尺子。"""

from __future__ import annotations

from core.workflow import VO_SENTENCE_MAX, vo_sentence_errors


def test_按标点切句后每句都不超长() -> None:
    vo = "先别急着下单，包带长度很多人都挑错了"  # 整段 18 字，但拆成两句就都合规

    assert vo_sentence_errors(vo) == []
    assert VO_SENTENCE_MAX == 20


def test_超过硬上限的那一句会被指出来() -> None:
    too_long = "这" * 21

    assert vo_sentence_errors(too_long) == [too_long]


def test_编辑页保存分镜时按单句判而不是整段() -> None:
    from ui.editor_page import _rows_to_shots

    row = {
        "时间码": "00:00-00:05",
        "景别": "中景",
        "画面": "镜头扫过柜台",
        "口播": "先别急着下单，包带长度很多人都挑错了",  # 整段 18 字，按句算 6 + 12
        "音效/BGM": "轻鼓点",
        "屏幕文字": "",
        "时长(s)": 5,
    }

    shots, error = _rows_to_shots([row])

    assert error == "", error
    assert shots and shots[0]["vo"] == row["口播"]


def test_编辑页遇到超长单句会说明是哪一句() -> None:
    from ui.editor_page import _rows_to_shots

    row = {
        "时间码": "00:00-00:05",
        "景别": "中景",
        "画面": "镜头扫过柜台",
        "口播": "这" * 21,
        "音效/BGM": "轻鼓点",
        "屏幕文字": "",
        "时长(s)": 5,
    }

    shots, error = _rows_to_shots([row])

    assert shots == []
    assert "21 字" in error and "单句上限 20 字" in error
