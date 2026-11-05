"""F-06 / F-07：审核流的两个补丁。

F-07：没有已核实来源的主张不能点「确认」——服务层硬拦，驳回永远可用。
F-06：正文改写把某条主张的原文删掉时，那条主张的审核结论必须作废，
      回到「待核实」并单独留痕，而不是把人的确认静默带到一个已经不存在的句子上。
"""

from __future__ import annotations

import pytest

from core.enums import ActorType, ClaimKind, EventAction, LinkStatus, ReviewStatus, TargetType
from services import review_service
from tests.factories import make_claim, make_content, make_link, make_project, make_source


def _setup(
    repo,
    *,
    body: str = "十月的石门坊，红叶正好。这个周末，来齐鲁看一场秋。",
    claim_text: str = "红叶节每年 10 月下旬举办",
    claim_kind: ClaimKind = ClaimKind.factual,
    review_status: ReviewStatus = ReviewStatus.needs_review,
    reviewer_note: str | None = None,
    link_status: LinkStatus | None = None,
):
    """建一个最小可审场景；link_status=None 表示这条主张没有任何来源关联。"""
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    content = make_content(project.id, body=body)
    claim_kwargs = {
        "text": claim_text,
        "claim_kind": claim_kind,
        "review_status": review_status,
    }
    if reviewer_note is not None:
        claim_kwargs["reviewer_note"] = reviewer_note
    claim = make_claim(content.id, **claim_kwargs)
    link = make_link(claim.id, project.id, "S1", link_status) if link_status else None
    repo.add_content_bundle(content, [claim], [link] if link else [], ())
    return project, content, claim


def _events(repo, project_id: str) -> list:
    return repo.list_events(project_id)


# ── F-07：来源是「确认」的前提 ─────────────────────────────────────────
def test_没有已核实来源的主张不能确认(repo):
    project, _, claim = _setup(repo)

    with pytest.raises(review_service.ReviewError) as excinfo:
        review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)

    assert "没有已核实的来源" in excinfo.value.message_zh
    assert repo.get_claim(claim.id).review_status is ReviewStatus.needs_review
    assert not [e for e in _events(repo, project.id) if e.action is EventAction.marked_reviewed]


def test_只有候选来源也不算已核实(repo):
    """claim_source 存在但校验没过，只是候选，不能拿来盖章。"""
    _, _, fresh = _setup(repo, link_status=LinkStatus.candidate)
    claim = repo.get_claim(fresh.id)
    assert claim.candidate_source_ids == ["S1"]
    assert claim.validated_source_ids == []

    with pytest.raises(review_service.ReviewError):
        review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)


def test_驳回不受来源限制(repo):
    """没有来源也可以驳回——「这条不成立」本身不需要证据链。"""
    _, _, claim = _setup(repo)

    updated = review_service.mark_claim(claim.id, ReviewStatus.rejected, repo=repo, note="资料没写")

    assert updated.review_status is ReviewStatus.rejected
    assert updated.reviewer_note == "资料没写"


def test_缺资料类主张没有来源也能确认(repo):
    """missing_info 是「这里缺资料」的记录，确认它是在确认缺口，不是在背书事实。"""
    _, _, claim = _setup(
        repo,
        claim_text="红叶节的具体票价尚未找到公开资料",
        claim_kind=ClaimKind.missing_info,
    )

    updated = review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)

    assert updated.review_status is ReviewStatus.human_confirmed


def test_有已核实来源就能确认(repo):
    _, _, claim = _setup(repo, link_status=LinkStatus.validated)

    updated = review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo, note="核对过")

    assert updated.review_status is ReviewStatus.human_confirmed
    assert updated.reviewer_note == "核对过"


def test_驳回后改判确认同样要来源(repo):
    """驳回 → 确认 也是确认；补了来源才放行。"""
    project, _, claim = _setup(repo)
    review_service.mark_claim(claim.id, ReviewStatus.rejected, repo=repo)

    with pytest.raises(review_service.ReviewError):
        review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)

    repo.add_claim_source(make_link(claim.id, project.id, "S1", LinkStatus.validated))
    updated = review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)
    assert updated.review_status is ReviewStatus.human_confirmed


def test_已经确认过的重复点击是幂等的(repo):
    """历史数据里已确认但无来源的主张，再点一次不能报错。"""
    _, _, claim = _setup(repo, review_status=ReviewStatus.human_confirmed)

    again = review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)

    assert again.review_status is ReviewStatus.human_confirmed


# ── F-06：正文改写后，失效的审核结论要作废 ─────────────────────────────
def _confirmed_claim(repo):
    """造一条已确认、带备注与已核实来源的主张。"""
    project, content, claim = _setup(
        repo,
        body="红叶节每年 10 月下旬举办，主会场在石门坊。",
        review_status=ReviewStatus.human_confirmed,
        reviewer_note="核对过",
        link_status=LinkStatus.validated,
    )
    return project, content, claim


def test_正文删掉主张后回到待核实(repo):
    project, content, claim = _confirmed_claim(repo)

    result = review_service.edit_content(
        content.id, repo=repo, body="改过的正文，不再提那场活动。", note="重写"
    )

    copied = repo.claims_for_content(result.content.id)[0]
    assert copied.review_status is ReviewStatus.needs_review, "原文都不在了，确认不能跟着走"
    assert "正文已改写，请重新核对" in copied.reviewer_note
    assert copied.reviewer_note.startswith("核对过"), "旧备注不能被覆盖"


def test_主张失效会单独留下_review_event(repo):
    project, content, _ = _confirmed_claim(repo)

    result = review_service.edit_content(content.id, repo=repo, body="改过的正文。")

    claim_events = [
        e
        for e in _events(repo, project.id)
        if e.action is EventAction.edited and e.target_type is TargetType.claim
    ]
    assert len(claim_events) == 1
    event = claim_events[0]
    assert event.target_id == result.claims[0].id
    assert event.before_status == "human_confirmed"
    assert event.after_status == "needs_review"
    assert "正文已改写" in event.note
    assert event.actor_type is ActorType.human
    # 正文级事件仍然只有一条，且带版本号
    content_events = [
        e
        for e in _events(repo, project.id)
        if e.action is EventAction.edited and e.target_type is TargetType.content
    ]
    assert len(content_events) == 1
    assert content_events[0].target_version == result.content.version


def test_只改无关文字不重置状态(repo):
    project, content, _ = _confirmed_claim(repo)

    result = review_service.edit_content(
        content.id,
        repo=repo,
        body="红叶节每年 10 月下旬举办，主会场在石门坊。这个周末就走。",
        note="补了一句结尾",
    )

    copied = repo.claims_for_content(result.content.id)[0]
    assert copied.review_status is ReviewStatus.human_confirmed, "主张原文还在，人的判断不该被清掉"
    assert copied.reviewer_note == "核对过"
    assert not [
        e
        for e in _events(repo, project.id)
        if e.action is EventAction.edited and e.target_type is TargetType.claim
    ]


def test_空白与引号差异不算改写(repo):
    """换行、空格、中英文引号只是排版，不应该被当成「主张被删」。"""
    _, content, _ = _setup(
        repo,
        body="红叶节每年 10 月下旬举办，主会场在石门坊。",
        claim_text="「红叶节」每年10月\n下旬举办",
        review_status=ReviewStatus.human_confirmed,
        link_status=LinkStatus.validated,
    )

    result = review_service.edit_content(
        content.id,
        repo=repo,
        body="红叶节每年 10 月下旬举办，主会场在石门坊。",
    )

    copied = repo.claims_for_content(result.content.id)[0]
    assert copied.review_status is ReviewStatus.human_confirmed


def test_已驳回的主张原文消失也回到待核实(repo):
    project, content, _ = _setup(
        repo,
        body="红叶节每年 10 月下旬举办，主会场在石门坊。",
        review_status=ReviewStatus.rejected,
        reviewer_note="和资料对不上",
    )

    result = review_service.edit_content(content.id, repo=repo, body="完全换掉的一段话。")

    copied = repo.claims_for_content(result.content.id)[0]
    assert copied.review_status is ReviewStatus.needs_review
    assert copied.reviewer_note == "和资料对不上；正文已改写，请重新核对"


def test_待核实的主张不会被重复标记(repo):
    """本来就待核实、也没人审过，正文改写不产生额外事件。"""
    project, content, _ = _setup(repo, body="红叶节每年 10 月下旬举办。")

    result = review_service.edit_content(content.id, repo=repo, body="完全不相关的一段话。")

    copied = repo.claims_for_content(result.content.id)[0]
    assert copied.review_status is ReviewStatus.needs_review
    assert not [
        e
        for e in _events(repo, project.id)
        if e.action is EventAction.edited and e.target_type is TargetType.claim
    ]

def test_版本冲突重试后事件写的是实际落库版本(repo, monkeypatch):
    """F-04 的收尾：仓库重试换了版本号，调用方不能还按旧版本写事件。"""
    project, content, _ = _setup(repo, link_status=LinkStatus.validated)
    # 卡住版本号：编辑时算出的版本永远是被占用的 v1，迫使仓库整包重插到 v2。
    monkeypatch.setattr(repo, "next_content_version", lambda *a, **k: 1)

    result = review_service.edit_content(
        content.id, repo=repo, body="换了一段全新的正文，原来的句子不在了。"
    )

    assert result.content.version == 2
    content_events = [
        e
        for e in _events(repo, project.id)
        if e.action is EventAction.edited and e.target_id == result.content.id
    ]
    assert content_events and content_events[0].target_version == 2
