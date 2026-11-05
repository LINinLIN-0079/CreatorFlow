"""「普通搜索 → 模型整理成资料」这一条链路（`services/search_digest_service.py`）。

要证明的边界：
1. 只用候选里的标题/摘要，不抓网页——所以喂进去的 block 里必须有链接与摘要；
2. 模型引用了不存在的编号 → 丢进 `skipped`，不假装成功；
3. 一条候选只整理成一条资料，不合并、不拆分；
4. 模型没给可用条目 → 抛 `SearchDigestError`，文案能直接给用户看；
5. 整理结果带出处（后面「主张指回资料」要靠它）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from core.enums import ProjectType
from core.schemas import Project
from services import search_digest_service as svc
from services.search_service import SearchHit


def make_project() -> Project:
    now = datetime.now(timezone.utc)
    return Project(
        id="prj_0123456789abcdef",
        name="测试项目",
        project_type=ProjectType.cultural_product,
        background="",
        goals="",
        audiences="",
        platforms="",
        tone="",
        content_constraints="",
        created_at=now,
        updated_at=now,
    )


def make_hits() -> tuple[SearchHit, ...]:
    return (
        SearchHit(title="琉璃烧制说明", url="http://a.example/1", snippet="温度 1200℃，出料 25 吨。"),
        SearchHit(title="产地资料", url="http://a.example/2", snippet="博山有 200 余家企业。"),
        SearchHit(title="价格参考", url="http://a.example/3", snippet="", ),
    )


class FakeLlm:
    def __init__(self, items: list[dict], *, boom: Exception | None = None) -> None:
        self.items = items
        self.boom = boom
        self.seen: dict[str, object] = {}

    def generate_json(self, module, *, out_model, project, sources, idempotency_key, extra=None, **kw):
        self.seen = {"module": module, "out_model": out_model, "extra": extra or {}}
        if self.boom is not None:
            raise self.boom
        data = out_model.model_validate({"items": self.items})
        return SimpleNamespace(data=data, llm=SimpleNamespace(attempts=("a",)))


def test_整理结果对回标题与出处() -> None:
    llm = FakeLlm(
        [
            {"index": 1, "title": "琉璃烧制温度", "body": "资料记载烧制温度 1200℃。"},
            {"index": 2, "title": "博山产区规模", "body": "资料记载当地有 200 余家企业。"},
        ]
    )
    result = svc.digest_hits(project=make_project(), hits=make_hits(), query="琉璃 烧制", llm=llm)

    assert [item.index for item in result.items] == [1, 2]
    assert result.items[0].url == "http://a.example/1"
    assert "（出处：http://a.example/1）" in result.items[0].as_source_text()
    assert llm.seen["module"] == "search_digest"
    # 喂进去的 block 必须带链接与摘要：模型只能改这几行字
    block = llm.seen["extra"]["hits_block"]
    assert "http://a.example/1" in block and "1200℃" in block


def test_模型编了不存在的编号时不假装成功() -> None:
    llm = FakeLlm(
        [
            {"index": 1, "title": "t1", "body": "只有第一条是真的。"},
            {"index": 9, "title": "t9", "body": "这条候选根本不存在。"},
        ]
    )
    result = svc.digest_hits(project=make_project(), hits=make_hits(), query="q", llm=llm)

    assert [item.index for item in result.items] == [1]
    assert result.skipped == (9,)
    assert "9" in result.note


def test_重复编号只入一次() -> None:
    llm = FakeLlm(
        [
            {"index": 1, "title": "a", "body": "第一次。"},
            {"index": 1, "title": "b", "body": "第二次（重复）。"},
        ]
    )
    result = svc.digest_hits(project=make_project(), hits=make_hits(), query="q", llm=llm)
    assert len(result.items) == 1
    assert result.items[0].body == "第一次。"


def test_模型没给可用条目时抛可读错误() -> None:
    llm = FakeLlm([])
    with pytest.raises(svc.SearchDigestError) as err:
        svc.digest_hits(project=make_project(), hits=make_hits(), query="q", llm=llm)
    assert "再点一次" in str(err.value)


def test_模型抛异常时翻译成人话() -> None:
    llm = FakeLlm([], boom=RuntimeError("boom"))
    with pytest.raises(svc.SearchDigestError) as err:
        svc.digest_hits(project=make_project(), hits=make_hits(), query="q", llm=llm)
    assert "整理失败" in str(err.value) and "RuntimeError" in str(err.value)


def test_没有候选时直接拒绝() -> None:
    with pytest.raises(svc.SearchDigestError):
        svc.digest_hits(project=make_project(), hits=(), query="q", llm=FakeLlm([]))


def test_默认最多整理六条() -> None:
    hits = tuple(
        SearchHit(title=f"t{i}", url=f"http://a.example/{i}", snippet="摘要") for i in range(1, 10)
    )
    llm = FakeLlm([{"index": i, "title": f"t{i}", "body": "正文"} for i in range(1, 10)])
    result = svc.digest_hits(project=make_project(), hits=hits, query="q", llm=llm)
    assert len(result.items) == svc.DIGEST_MAX_ITEMS == 6
    assert result.skipped  # 7/8/9 号越界，如实报出来
