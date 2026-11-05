"""F-06 后半：正文改过之后，新句子必须重新过一遍人工核实。

覆盖四件事：
1. 新句子会被抽成 ``needs_review``，已有主张的原文不算重复；
2. 模型抽不出来时，保存照常成功，只是把失败原因带回来；
3. 正文没改（只改了备注/分镜）时不白调一次模型；
4. 离线 mock 模式也认识这个新模块，演示时点保存不会炸。
"""

from __future__ import annotations

from types import SimpleNamespace

from core.enums import (
    EventAction,
    LinkStatus,
    LlmErrorClass,
    ReviewStatus,
    Stage,
    TargetType,
)
from core.llm_io import ClaimExtractOut, ClaimOut
from services import review_service
from services.claim_recheck_service import NEW_CLAIM_NOTE
from services.llm_client import LlmError, _STAGE_BY_MODULE
from services.mock_llm import synthesize
from tests.factories import make_claim, make_content, make_link, make_project, make_source


class FakeLLM:
    """只实现 generate_json 的最小替身，记录被调用的模块与参数。"""

    def __init__(self, *, claims=(), error: LlmError | None = None) -> None:
        self.calls: list[str] = []
        self.kwargs: dict = {}
        self._claims = list(claims)
        self._error = error

    def generate_json(self, module: str, **kwargs):
        self.calls.append(module)
        self.kwargs = kwargs
        if self._error is not None:
            raise self._error
        return SimpleNamespace(
            data=ClaimExtractOut(claims=self._claims),
            attempts=("第 1 次",),
        )


def _setup(
    repo,
    *,
    body: str = "十月的石门坊，红叶正好。这个周末，来齐鲁看一场秋。",
    claim_text: str = "红叶节每年 10 月下旬举办",
    review_status: ReviewStatus = ReviewStatus.needs_review,
    link_status: LinkStatus | None = None,
):
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))
    content = make_content(project.id, body=body)
    claim = make_claim(content.id, text=claim_text, review_status=review_status)
    link = make_link(claim.id, project.id, "S1", link_status) if link_status else None
    repo.add_content_bundle(content, [claim], [link] if link else [], ())
    return project, content, claim


def test_编辑保存后新句子被抽成待核实主张(repo):
    project, content, _ = _setup(repo)
    llm = FakeLLM(
        claims=[
            ClaimOut(text="门票 120 元一张"),
            ClaimOut(text="红叶节每年 10 月下旬举办"),  # 已在册，不该重复
        ]
    )

    result = review_service.edit_content(
        content.id, repo=repo, body=content.body + "\n门票 120 元一张，学生半价。", llm=llm
    )

    assert result.content.version == 2
    assert result.recheck is not None
    assert (result.recheck.added, result.recheck.skipped) == (1, 1)
    assert llm.calls == ["claim_extract"]

    claims = repo.claims_for_content(result.content.id)
    added = [claim for claim in claims if claim.text == "门票 120 元一张"]
    assert len(added) == 1
    assert added[0].review_status is ReviewStatus.needs_review
    assert added[0].reviewer_note == NEW_CLAIM_NOTE
    assert added[0].seq == 2  # 接在旧主张后面，不重排人的既有判断

    events = [event for event in repo.list_events(project.id) if event.target_id == added[0].id]
    assert [event.action for event in events] == [EventAction.generated]
    assert events[0].target_type is TargetType.claim
    assert "重新抽取" in events[0].note


def test_抽取失败不回滚这次保存(repo):
    _, content, _ = _setup(repo)
    error = LlmError(LlmErrorClass.INVALID_JSON, "模型返回的 JSON 无法解析", attempts=())
    llm = FakeLLM(error=error)

    result = review_service.edit_content(
        content.id, repo=repo, body="完全重写的一段，只有口号，没有事实。", llm=llm
    )

    assert result.content.version == 2
    assert result.content.body.startswith("完全重写")
    assert result.recheck is not None
    assert result.recheck.error == "模型返回的 JSON 无法解析"
    assert result.recheck.added == 0
    assert len(repo.claims_for_content(result.content.id)) == 1


def test_正文没改就不调用模型(repo):
    _, content, _ = _setup(repo)
    llm = FakeLLM(claims=[ClaimOut(text="不该被抽出来")])

    result = review_service.edit_content(
        content.id, repo=repo, body=content.body, note="只补一句备注", llm=llm
    )

    assert llm.calls == []
    assert result.recheck is None


def test_重新抽取不重置正文里仍在的已确认主张(repo):
    _, content, _ = _setup(
        repo,
        body="红叶节每年 10 月下旬举办。十月的石门坊，红叶正好。",
        review_status=ReviewStatus.human_confirmed,
        link_status=LinkStatus.validated,
    )
    llm = FakeLLM(
        claims=[
            ClaimOut(text="红叶节每年 10 月下旬举办"),
            ClaimOut(text="主会场在石门坊景区"),
        ]
    )

    result = review_service.edit_content(
        content.id,
        repo=repo,
        body=content.body + "\n主会场在石门坊景区。",
        llm=llm,
    )

    claims = repo.claims_for_content(result.content.id)
    old = [claim for claim in claims if claim.text == "红叶节每年 10 月下旬举办"][0]
    assert old.review_status is ReviewStatus.human_confirmed
    assert result.recheck.added == 1


def test_候选来源只保留本项目真实存在的编号(repo):
    _, content, _ = _setup(repo)
    llm = FakeLLM(
        claims=[ClaimOut(text="门票 120 元一张", candidate_source_ids=["S1", "S9"])]
    )

    result = review_service.edit_content(
        content.id, repo=repo, body=content.body + "\n门票 120 元一张。", llm=llm
    )

    added = [
        claim
        for claim in repo.claims_for_content(result.content.id)
        if claim.text == "门票 120 元一张"
    ][0]
    assert added.candidate_source_ids == ["S1"]
    assert added.validated_source_ids == []
    assert [link.link_status for link in repo.claim_links(added.id)] == [LinkStatus.candidate]


def test_抽取结果允许为空(repo):
    """改成了纯抒情也不算失败：没有新的核对项就是空列表。"""
    _, content, _ = _setup(repo)
    llm = FakeLLM(claims=[])

    result = review_service.edit_content(
        content.id, repo=repo, body="秋天的风，吹过山岗。", llm=llm
    )

    assert result.recheck is not None
    assert result.recheck.added == 0
    assert len(repo.claims_for_content(result.content.id)) == 1


def test_离线模式也能重新抽取():
    """mock 模式必须支持新模块，否则离线演示点保存会直接报错。"""
    out = synthesize(
        "claim_extract",
        project=make_project(),
        sources=[],
        extra={"body_block": "门票 120 元。欢迎来玩！"},
    )
    assert [claim.text for claim in out.claims] == ["门票 120 元"]
    assert _STAGE_BY_MODULE["claim_extract"] is Stage.claim_check
