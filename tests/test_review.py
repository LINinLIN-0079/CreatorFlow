"""REV 组：人工审核与人工编辑（P3 的核心红线）。

这些用例盯的是需求书 §7 的三条：状态只能人来定、来源关联不等于事实确认、
每次改动都留痕。任何一条挂了，答辩时那句「没有人能伪造已核实」就不成立了。
"""

from __future__ import annotations

import pytest

from core.enums import ActorType, EventAction, ReviewStatus, TargetType
from core.schemas import Claim
from services import review_service
from tests.factories import make_claim, make_content, make_link, make_project, make_source


def _setup(repo, *, content_type=None, n_claims: int = 2, with_links: bool = True):
    """建一个最小可审场景：项目 + 一条资料 + 一条内容 + n 条主张。"""
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    kwargs = {}
    if content_type is not None:
        kwargs["content_type"] = content_type
    content = make_content(project.id, **kwargs)
    claims: list[Claim] = []
    links = []
    for i in range(n_claims):
        claim = make_claim(content.id, seq=i + 1, text=f"第 {i + 1} 条事实性主张")
        claims.append(claim)
        if with_links:
            links.append(make_link(claim.id, project.id, "S1"))
    repo.add_content_bundle(content, claims, links, ())
    return project, content, claims


# ── 状态入口 ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("actor", [ActorType.ai, ActorType.system, "ai", "system"])
def test_rev_01_non_human_cannot_mark(repo, actor):
    """模型与系统改审核状态，必须在第一步被拒。"""
    _, _, claims = _setup(repo)

    with pytest.raises(review_service.HumanConfirmationRequired) as excinfo:
        review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo, actor=actor)

    assert "人工" in excinfo.value.message_zh
    # 数据库里没有任何变化
    assert repo.get_claim(claims[0].id).review_status is ReviewStatus.needs_review


def test_rev_02_unknown_actor_string_is_rejected(repo):
    _, _, claims = _setup(repo)

    with pytest.raises(review_service.HumanConfirmationRequired):
        review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo, actor="robot")


def test_rev_03_human_confirms_claim(repo):
    _, _, claims = _setup(repo)

    updated = review_service.mark_claim(
        claims[0].id, ReviewStatus.human_confirmed, repo=repo, note="已核对工序资料"
    )

    assert updated.review_status is ReviewStatus.human_confirmed
    assert updated.reviewer_note == "已核对工序资料"
    assert repo.get_claim(claims[0].id).review_status is ReviewStatus.human_confirmed


def test_rev_04_marking_writes_event(repo):
    project, content, claims = _setup(repo)

    review_service.mark_claim(
        claims[0].id,
        ReviewStatus.human_confirmed,
        repo=repo,
        note="来源 S1 已读过",
        actor_label="zhang",
    )

    events = [e for e in repo.list_events(project.id) if e.target_id == claims[0].id]
    assert len(events) == 1
    event = events[0]
    assert event.action is EventAction.marked_reviewed
    assert event.target_type is TargetType.claim
    assert event.before_status == "needs_review"
    assert event.after_status == "human_confirmed"
    assert event.actor_type is ActorType.human
    assert event.actor_label == "zhang"
    assert event.note == "来源 S1 已读过"


def test_rev_05_same_status_is_idempotent(repo):
    project, _, claims = _setup(repo)
    review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)

    again = review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)

    assert again.review_status is ReviewStatus.human_confirmed
    events = [e for e in repo.list_events(project.id) if e.target_id == claims[0].id]
    assert len(events) == 1, "重复点击同一状态不应产生第二条事件"


def test_rev_06_same_status_with_new_note_leaves_trace(repo):
    project, _, claims = _setup(repo)
    review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)

    review_service.mark_claim(
        claims[0].id, ReviewStatus.human_confirmed, repo=repo, note="补一句：也核对了日期"
    )

    updated = repo.get_claim(claims[0].id)
    assert updated.reviewer_note == "补一句：也核对了日期"
    events = [e for e in repo.list_events(project.id) if e.target_id == claims[0].id]
    assert len(events) == 2
    assert events[0].before_status == events[0].after_status == "human_confirmed"


def test_rev_07_cannot_go_back_to_needs_review(repo):
    """确认过的不能退回「待核实」——只能用驳回表达否定。"""
    _, _, claims = _setup(repo)
    review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)

    with pytest.raises(review_service.ReviewError) as excinfo:
        review_service.mark_claim(claims[0].id, ReviewStatus.needs_review, repo=repo)

    assert "不允许" in excinfo.value.message_zh


def test_rev_08_rejected_can_be_overturned(repo):
    _, _, claims = _setup(repo)
    review_service.mark_claim(claims[0].id, ReviewStatus.rejected, repo=repo, note="资料没写")

    updated = review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)

    assert updated.review_status is ReviewStatus.human_confirmed


def test_rev_09_unknown_claim_or_status(repo):
    _, _, claims = _setup(repo)

    with pytest.raises(review_service.ReviewError):
        review_service.mark_claim("clm_0000000000000000", ReviewStatus.human_confirmed, repo=repo)

    with pytest.raises(review_service.ReviewError):
        review_service.mark_claim(claims[0].id, "approved", repo=repo)


# ── 人工编辑 ────────────────────────────────────────────────────────────
def test_rev_10_edit_creates_new_version(repo):
    project, content, _ = _setup(repo)

    result = review_service.edit_content(
        content.id, repo=repo, body="改过的正文：十月的石门坊，红叶最好看。", note="润色开头"
    )

    assert result.content.version == content.version + 1
    assert result.content.id != content.id
    versions = [c.version for c in repo.list_contents(project.id)]
    assert sorted(versions) == [1, 2], "旧版本必须保留，不能被覆盖"


def test_rev_11_edit_carries_claims_and_status(repo):
    project, content, claims = _setup(repo, n_claims=2)
    review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo, note="核对过")

    result = review_service.edit_content(
        content.id,
        repo=repo,
        body="新正文，主张不变：第 1 条事实性主张，第 2 条事实性主张。",
    )

    copied = repo.claims_for_content(result.content.id)
    assert len(copied) == 2
    assert {c.id for c in copied}.isdisjoint({c.id for c in claims}), "新版本应当有全新的主张记录"
    assert copied[0].review_status is ReviewStatus.human_confirmed, "人做过的判断要跟着版本走"
    assert copied[0].reviewer_note == "核对过"
    assert copied[1].review_status is ReviewStatus.needs_review
    # 来源关联也要跟着复制
    links = repo.claim_links(copied[0].id)
    assert [link.source_id for link in links] == ["S1"]


def test_rev_12_edit_is_traced(repo):
    project, content, _ = _setup(repo)

    result = review_service.edit_content(content.id, repo=repo, body="改后的正文", note="重写")

    events = [e for e in repo.list_events(project.id) if e.action is EventAction.edited]
    assert len(events) == 1
    event = events[0]
    assert event.target_type is TargetType.content
    assert event.target_id == result.content.id
    assert event.target_version == result.content.version
    assert event.before_text == content.body
    assert event.after_text == "改后的正文"
    assert event.actor_type is ActorType.human


@pytest.mark.parametrize(
    "body, title",
    [("", None), ("   ", None), ("x" * 20_001, None), ("正文没问题", "   ")],
)
def test_rev_13_edit_rejects_bad_input(repo, body, title):
    _, content, _ = _setup(repo)

    with pytest.raises(review_service.ReviewError):
        review_service.edit_content(content.id, repo=repo, body=body, title=title)


def test_rev_14_edit_requires_human(repo):
    _, content, _ = _setup(repo)

    with pytest.raises(review_service.HumanConfirmationRequired):
        review_service.edit_content(content.id, repo=repo, body="AI 也想改一版", actor=ActorType.ai)

    assert len(repo.list_contents(content.project_id)) == 1


def test_rev_15_video_edit_keeps_shots(repo):
    from core.enums import ContentType

    _, content, _ = _setup(repo, content_type=ContentType.short_video_script, n_claims=1)

    result = review_service.edit_content(content.id, repo=repo, body="改过的口播稿")

    assert result.content.structured_sections["shots"], "编辑正文不能把分镜弄丢"


def test_rev_16_review_summary_counts(repo):
    project, content, claims = _setup(repo, n_claims=3)
    review_service.mark_claim(claims[0].id, ReviewStatus.human_confirmed, repo=repo)
    review_service.mark_claim(claims[1].id, ReviewStatus.rejected, repo=repo)

    rows = review_service.review_summary(repo, project.id)

    assert len(rows) == 1
    row = rows[0]
    assert (row.pending, row.confirmed, row.rejected, row.total) == (1, 1, 1, 3)
    assert row.all_reviewed is False
    assert row.content_id == content.id


def test_rev_17_summary_all_reviewed(repo):
    project, _, claims = _setup(repo, n_claims=2)
    for claim in claims:
        review_service.mark_claim(claim.id, ReviewStatus.human_confirmed, repo=repo)

    row = review_service.review_summary(repo, project.id)[0]

    assert row.pending == 0
    assert row.all_reviewed is True
