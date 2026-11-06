"""事实卡 / 矛盾 / 缺口：这层是"读懂资料"，所以测试盯的是两件事——
卡必须是原文里的句子（查不到就丢），矛盾必须由代码判（不靠模型和稀泥）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from core.schemas import Project, ProjectType, SourceDocument, SourceType
from services import insight_service
from services.insight_service import FactCard, FactCardError, detect_conflicts


def _project() -> Project:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Project(
        id="prj_0000000000000001",
        name="风筝纹样帆布包",
        project_type=ProjectType.cultural_product,
        background="本地小工作室做文创",
        goals="让更多人知道",
        created_at=now,
        updated_at=now,
    )


def _source(source_id: str, title: str, content: str) -> SourceDocument:
    return SourceDocument(
        project_id="prj_0000000000000001",
        source_id=source_id,
        title=title,
        content=content,
        source_type=SourceType.user_provided,
        is_demo_data=False,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


@dataclass
class _FakeRun:
    data: object
    attempts: tuple[object, ...] = (object(),)


class _FakeLlm:
    """只回一份写死的 JSON；用来验证服务层的过滤与判定逻辑。"""

    def __init__(self, payload) -> None:
        self.payload = payload
        self.calls: list[tuple[str, dict]] = []

    def generate_json(self, module, *, out_model, project, sources, idempotency_key, extra):  # noqa: ANN001
        self.calls.append((module, dict(extra)))
        return _FakeRun(data=out_model.model_validate(self.payload))


def _cards_payload(*cards: dict) -> dict:
    return {"cards": list(cards)}


def test_引用原文的卡被保留_查不到的卡被丢弃():
    source = _source("S1", "规格表", "帆布包主体为 12 安棉帆布，出厂价 129 元。")
    payload = _cards_payload(
        {"source_no": "S1", "kind": "数字", "subject": "售价", "value": "129 元", "quote": "出厂价 129 元"},
        {"source_no": "S1", "kind": "数字", "subject": "克重", "value": "16 安", "quote": "16 安帆布"},
    )
    result = insight_service.extract_cards(
        project=_project(), sources=[source], llm=_FakeLlm(payload)
    )
    assert [card.value for card in result.cards] == ["129 元"]
    assert result.dropped_quotes == 1
    assert "原文里找不到" in result.note


def test_引用了不存在的资料编号_记数且不入卡():
    source = _source("S1", "规格表", "出厂价 129 元。")
    payload = _cards_payload(
        {"source_no": "S9", "kind": "数字", "subject": "售价", "value": "129 元", "quote": "出厂价 129 元"}
    )
    result = insight_service.extract_cards(
        project=_project(), sources=[source], llm=_FakeLlm(payload)
    )
    assert result.cards == ()
    assert result.dropped_sources == 1


def test_同一件事两个不同值算矛盾_同义写法不算():
    a = FactCard("S1", "数字", "出料量", "25 吨", "出料量由 25 吨增至 46 吨")
    b = FactCard("S2", "数字", "出料量", "30 吨", "年出料量 30 吨")
    c = FactCard("S3", "数字", "出料量", "25吨", "出料量 25吨")
    conflicts = detect_conflicts([a, b, c])
    assert len(conflicts) == 1
    assert conflicts[0].subject == "出料量"
    assert set(conflicts[0].values) == {"25 吨", "30 吨", "25吨"}


def test_只有一条卡不算矛盾():
    card = FactCard("S1", "数字", "售价", "129 元", "售价 129 元")
    assert detect_conflicts([card]) == ()


def test_缺口清单可解析():
    source = _source("S1", "规格表", "出厂价 129 元。")
    cards = insight_service.extract_cards(
        project=_project(),
        sources=[source],
        llm=_FakeLlm(
            _cards_payload(
                {"source_no": "S1", "kind": "数字", "subject": "售价", "value": "129 元", "quote": "出厂价 129 元"}
            )
        ),
    ).cards
    llm = _FakeLlm(
        {
            "cards_needed": [
                {"topic": "交付周期", "missing": "缺标准单实际天数", "why": "只能写「尽快发货」"}
            ]
        }
    )
    gaps = insight_service.find_gaps(project=_project(), cards=cards, llm=llm)
    assert gaps[0].topic == "交付周期"
    assert llm.calls[0][1]["card_count"] == "1"


def test_没有资料时给中文提示():
    try:
        insight_service.extract_cards(project=_project(), sources=[], llm=_FakeLlm(_cards_payload()))
    except FactCardError as exc:
        assert "还没有资料" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应当抛 FactCardError")


def test_没有卡时不让找缺口():
    try:
        insight_service.find_gaps(project=_project(), cards=[], llm=_FakeLlm({"cards_needed": []}))
    except FactCardError as exc:
        assert "还没有事实卡" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应当抛 FactCardError")
