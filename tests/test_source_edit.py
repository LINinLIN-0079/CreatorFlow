"""F-05：改了资料正文之后，人已经审过的主张必须退回待核实。

为什么单独一个文件：这些断言横跨 source_document、claim_source、claim、
review_event 四张表，而且还要证明"只追加不覆盖、只改正文才触发、只退回这条
资料关联到的主张"，塞进 STOR 组的契约测试里会把那些用例撑散。
"""

from __future__ import annotations

from core.enums import (
    ActorType,
    EventAction,
    LinkStatus,
    ReviewStatus,
    TargetType,
)
from storage.repository import SOURCE_REVISED_NOTE
from tests.factories import make_claim, make_content, make_link, make_project, make_source


def _reviewed_claim(
    repo,
    *,
    status: ReviewStatus = ReviewStatus.human_confirmed,
    note: str = "与官网一致",
):
    """造一条"已被人审过、挂着 validated 来源"的主张，返回 (project, claim)。"""
    project = repo.create_project(make_project())
    source = repo.add_source(
        make_source(project.id, source_id="S1", content="40x36cm 的尺寸")
    )
    content = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(content.id, text="尺寸是 40x36cm"))
    repo.add_claim_source(make_link(claim.id, project.id, source.source_id))
    claim = repo.set_claim_status(claim.id, status, note=note)
    return project, claim


def test_改正文会把已确认主张退回待核实并追加备注(repo) -> None:
    project, claim = _reviewed_claim(repo)

    result = repo.update_source(project.id, "S1", content="40x36cm 的尺寸（已更新）")

    assert result is not None
    assert result.reset_claim_count == 1
    refreshed = repo.get_claim(claim.id)
    assert refreshed is not None
    assert refreshed.review_status is ReviewStatus.needs_review
    # 人写的那句话必须还在：系统只能追加，不能覆盖。
    assert "与官网一致" in refreshed.reviewer_note
    assert SOURCE_REVISED_NOTE in refreshed.reviewer_note
    # 旧的"已验证"关联也一并清掉，下次校验要重新走来源。
    assert refreshed.validated_source_ids == []

    edited = [
        event
        for event in repo.list_events(project.id)
        if event.target_id == claim.id and event.action is EventAction.edited
    ]
    assert len(edited) == 1
    event = edited[0]
    assert event.target_type is TargetType.claim
    assert event.actor_type is ActorType.system
    assert event.before_status == str(ReviewStatus.human_confirmed)
    assert event.after_status == str(ReviewStatus.needs_review)
    assert event.target_version == 1


def test_已驳回主张也退回待核实(repo) -> None:
    project, claim = _reviewed_claim(
        repo, status=ReviewStatus.rejected, note="来源不支持这个说法"
    )

    result = repo.update_source(project.id, "S1", content="换了一种说法")

    assert result.reset_claim_count == 1
    refreshed = repo.get_claim(claim.id)
    assert refreshed.review_status is ReviewStatus.needs_review
    assert "来源不支持这个说法" in refreshed.reviewer_note
    assert SOURCE_REVISED_NOTE in refreshed.reviewer_note


def test_只改标题不重置主张(repo) -> None:
    project, claim = _reviewed_claim(repo)

    result = repo.update_source(project.id, "S1", title="只换个标题")

    assert result.reset_claim_count == 0
    refreshed = repo.get_claim(claim.id)
    assert refreshed.review_status is ReviewStatus.human_confirmed
    assert refreshed.reviewer_note == "与官网一致"
    assert refreshed.validated_source_ids == ["S1"]  # 关联也不该被动
    assert [
        event
        for event in repo.list_events(project.id)
        if event.target_type is TargetType.claim
    ] == []


def test_待核实主张不重复退回也不写事件(repo) -> None:
    project, claim = _reviewed_claim(
        repo, status=ReviewStatus.needs_review, note="还没人看过"
    )

    result = repo.update_source(project.id, "S1", content="改了正文")

    assert result.reset_claim_count == 0
    refreshed = repo.get_claim(claim.id)
    assert refreshed.review_status is ReviewStatus.needs_review
    assert refreshed.reviewer_note == "还没人看过"
    assert [
        event
        for event in repo.list_events(project.id)
        if event.action is EventAction.edited
    ] == []


def test_候选关联也触发退回(repo) -> None:
    project = repo.create_project(make_project())
    source = repo.add_source(make_source(project.id, source_id="S1"))
    content = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(content.id))
    repo.add_claim_source(
        make_link(claim.id, project.id, source.source_id, link_status=LinkStatus.candidate)
    )
    repo.set_claim_status(claim.id, ReviewStatus.human_confirmed, note="看过候选来源")

    result = repo.update_source(project.id, "S1", content="候选来源被改了")

    assert result.reset_claim_count == 1
    assert repo.get_claim(claim.id).review_status is ReviewStatus.needs_review


def test_其他资料关联的主张不受影响(repo) -> None:
    project = repo.create_project(make_project())
    repo.add_source(make_source(project.id, source_id="S1"))
    repo.add_source(make_source(project.id, source_id="S2", title="另一条资料"))
    content = repo.add_content(make_content(project.id))
    first = repo.add_claim(make_claim(content.id, seq=1))
    second = repo.add_claim(make_claim(content.id, seq=2))
    repo.add_claim_source(make_link(first.id, project.id, "S1"))
    repo.add_claim_source(make_link(second.id, project.id, "S2"))
    repo.set_claim_status(first.id, ReviewStatus.human_confirmed, note="A")
    repo.set_claim_status(second.id, ReviewStatus.human_confirmed, note="B")

    result = repo.update_source(project.id, "S1", content="只改了 S1")

    assert result.reset_claim_count == 1
    assert repo.get_claim(first.id).review_status is ReviewStatus.needs_review
    assert repo.get_claim(second.id).review_status is ReviewStatus.human_confirmed
    assert repo.get_claim(second.id).reviewer_note == "B"


def test_正文没变不重置(repo) -> None:
    project, claim = _reviewed_claim(repo)

    result = repo.update_source(project.id, "S1", content="40x36cm 的尺寸")

    assert result.reset_claim_count == 0
    assert repo.get_claim(claim.id).review_status is ReviewStatus.human_confirmed
