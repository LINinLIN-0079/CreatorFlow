"""人工审核：把"模型说有关系"变成"我确认有关系"。

这是全项目**唯一**能写 `review_status` 的地方。三条规则：

1. 采纳实体 ≠ 采纳关系。关系要单独点，因为"这两个东西存在"和"它们之间是这种关系"
   是两件事，前者成立不蕴含后者。
2. 采纳关系前，两端必须已被采纳。否则图上会出现一条指向"被驳回的实体"的边。
3. 每次改动都留一条 `review_event`（含改动前后），事后能回答"谁把这条改了"。

人改过的实体 `edited=True`：导出时会在报告里标出来，提醒读者"这是人工改写的，
不是模型原话"。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from core.enums import (
    ActorType,
    EntityType,
    EventAction,
    MessageStatus,
    RelationType,
    ReviewStatus,
    TargetType,
)
from core.ids import new_id, utcnow
from core.schemas import CandidateEntity, CandidateRelation, ReviewEvent
from services.errors import ServiceError
from storage.repository import Repository

STATUS_ZH: dict[ReviewStatus, str] = {
    ReviewStatus.needs_review: "待审核",
    ReviewStatus.approved: "已采纳",
    ReviewStatus.rejected: "已驳回",
}

ACTION_ZH: dict[EventAction, str] = {
    EventAction.imported: "导入",
    EventAction.extracted: "提取",
    EventAction.edited: "修改",
    EventAction.approved: "采纳",
    EventAction.rejected: "驳回",
    EventAction.merged: "合并",
    EventAction.exported: "导出",
    EventAction.reset: "重置",
}

TARGET_ZH: dict[TargetType, str] = {
    TargetType.message: "消息",
    TargetType.entity: "实体",
    TargetType.relation: "关系",
    TargetType.node: "节点",
    TargetType.edge: "边",
    TargetType.export: "导出",
}


def _event(
    *,
    target_type: TargetType,
    target_id: str,
    action: EventAction,
    before_status: str | None = None,
    after_status: str | None = None,
    before_text: str | None = None,
    after_text: str | None = None,
    note: str = "",
    actor: ActorType = ActorType.human,
) -> ReviewEvent:
    return ReviewEvent(
        id=new_id("review"),
        target_type=target_type,
        target_id=target_id,
        action=action,
        before_status=before_status,
        after_status=after_status,
        before_text=before_text,
        after_text=after_text,
        actor_type=actor,
        actor_label="local_user" if actor is ActorType.human else "system",
        note=note[:300],
        created_at=utcnow(),
    )


def _status_action(status: ReviewStatus) -> EventAction:
    """状态变更 → 事件动作：改回待审核是"重置"，不能记成"驳回"。"""
    if status is ReviewStatus.approved:
        return EventAction.approved
    if status is ReviewStatus.rejected:
        return EventAction.rejected
    return EventAction.reset


def _set_entity_status(
    repo: Repository,
    entity: CandidateEntity,
    status: ReviewStatus,
    note: str,
) -> CandidateEntity:
    updated = entity.model_copy(
        update={
            "review_status": status,
            "reviewer_note": note.strip()[:200] or entity.reviewer_note,
            "updated_at": utcnow(),
        }
    )
    repo.save_entity(updated)
    repo.add_event(
        _event(
            target_type=TargetType.entity,
            target_id=entity.id,
            action=_status_action(status),
            before_status=entity.review_status.value,
            after_status=status.value,
            before_text=entity.name,
            note=note,
        )
    )
    _sync_message_status(repo, entity.message_id)
    return updated


def _set_relation_status(
    repo: Repository,
    relation: CandidateRelation,
    status: ReviewStatus,
    note: str,
) -> CandidateRelation:
    updated = relation.model_copy(
        update={
            "review_status": status,
            "reviewer_note": note.strip()[:200] or relation.reviewer_note,
            "updated_at": utcnow(),
        }
    )
    repo.save_relation(updated)
    repo.add_event(
        _event(
            target_type=TargetType.relation,
            target_id=relation.id,
            action=_status_action(status),
            before_status=relation.review_status.value,
            after_status=status.value,
            note=note,
        )
    )
    _sync_message_status(repo, relation.message_id)
    return updated


def _require_entity(repo: Repository, entity_id: str) -> CandidateEntity:
    entity = repo.get_entity(entity_id)
    if entity is None:
        raise ServiceError("这条实体已经不存在了（可能被重新提取覆盖），请刷新页面。")
    return entity


def _require_relation(repo: Repository, relation_id: str) -> CandidateRelation:
    relation = repo.get_relation(relation_id)
    if relation is None:
        raise ServiceError("这条关系已经不存在了（可能被重新提取覆盖），请刷新页面。")
    return relation


def approve_entity(repo: Repository, entity_id: str, note: str = "") -> CandidateEntity:
    return _set_entity_status(repo, _require_entity(repo, entity_id), ReviewStatus.approved, note)


def reject_entity(repo: Repository, entity_id: str, note: str = "") -> CandidateEntity:
    return _set_entity_status(repo, _require_entity(repo, entity_id), ReviewStatus.rejected, note)


def reset_entity(repo: Repository, entity_id: str) -> CandidateEntity:
    return _set_entity_status(repo, _require_entity(repo, entity_id), ReviewStatus.needs_review, "")


def approve_relation(repo: Repository, relation_id: str, note: str = "") -> CandidateRelation:
    relation = _require_relation(repo, relation_id)
    left = repo.get_entity(relation.from_id)
    right = repo.get_entity(relation.to_id)
    if left is None or right is None:
        raise ServiceError("这条关系的某一端已经不存在了，请先重新提取这条消息。")
    if left.review_status is ReviewStatus.rejected or right.review_status is ReviewStatus.rejected:
        raise ServiceError(
            f"「{left.name}」或「{right.name}」已被驳回，这条关系无法采纳。"
            "先把实体改回待审核，再确认关系。"
        )
    if left.review_status is not ReviewStatus.approved or right.review_status is not ReviewStatus.approved:
        raise ServiceError(
            f"请先采纳两端实体（「{left.name}」「{right.name}」），再采纳它们之间的关系。"
        )
    return _set_relation_status(repo, relation, ReviewStatus.approved, note)


def reject_relation(repo: Repository, relation_id: str, note: str = "") -> CandidateRelation:
    return _set_relation_status(repo, _require_relation(repo, relation_id), ReviewStatus.rejected, note)


def reset_relation(repo: Repository, relation_id: str) -> CandidateRelation:
    return _set_relation_status(repo, _require_relation(repo, relation_id), ReviewStatus.needs_review, "")


def edit_entity(
    repo: Repository,
    entity_id: str,
    *,
    name: str | None = None,
    etype: EntityType | None = None,
    description: str | None = None,
    note: str = "",
) -> CandidateEntity:
    entity = _require_entity(repo, entity_id)
    new_name = (name if name is not None else entity.name).strip()
    if not new_name:
        raise ServiceError("实体名称不能为空。")
    if len(new_name) > 60:
        raise ServiceError("实体名称不超过 60 个字。")
    changes: list[str] = []
    if new_name != entity.name:
        changes.append(f"名称「{entity.name}」→「{new_name}」")
    if etype is not None and etype is not entity.etype:
        changes.append(f"类型 {entity.etype.value} → {etype.value}")
    if description is not None and description.strip() != entity.description:
        changes.append("说明已修改")

    updated = entity.model_copy(
        update={
            "name": new_name,
            "etype": etype or entity.etype,
            "description": (description if description is not None else entity.description).strip()[:300],
            "reviewer_note": note.strip()[:200] or entity.reviewer_note,
            "edited": True,
            "updated_at": utcnow(),
        }
    )
    repo.save_entity(updated)
    repo.add_event(
        _event(
            target_type=TargetType.entity,
            target_id=entity.id,
            action=EventAction.edited,
            before_text=entity.name,
            after_text=new_name,
            note="；".join(changes) or note,
        )
    )
    return updated


def edit_relation(
    repo: Repository,
    relation_id: str,
    *,
    rtype: RelationType | None = None,
    description: str | None = None,
    note: str = "",
) -> CandidateRelation:
    relation = _require_relation(repo, relation_id)
    updated = relation.model_copy(
        update={
            "rtype": rtype or relation.rtype,
            "description": (description if description is not None else relation.description).strip()[:300],
            "reviewer_note": note.strip()[:200] or relation.reviewer_note,
            "updated_at": utcnow(),
        }
    )
    repo.save_relation(updated)
    repo.add_event(
        _event(
            target_type=TargetType.relation,
            target_id=relation.id,
            action=EventAction.edited,
            before_text=relation.rtype.value,
            after_text=updated.rtype.value,
            note=note,
        )
    )
    return updated


def approve_message(repo: Repository, message_id: str) -> tuple[int, int]:
    """一键采纳该消息下所有还能采纳的东西。返回 (采纳实体数, 采纳关系数)。

    关系只在两端都采纳之后才采纳；这一条由 `approve_relation` 兜住，
    所以这里先跑实体、再跑关系。
    """
    entities = repo.list_entities(message_id)
    approved_entities = 0
    for entity in entities:
        if entity.review_status is ReviewStatus.needs_review:
            approve_entity(repo, entity.id, "一键采纳")
            approved_entities += 1

    approved_relations = 0
    for relation in repo.list_relations(message_id):
        if relation.review_status is not ReviewStatus.needs_review:
            continue
        try:
            approve_relation(repo, relation.id, "一键采纳")
        except ServiceError:
            continue
        approved_relations += 1
    return approved_entities, approved_relations


def _sync_message_status(repo: Repository, message_id: str) -> None:
    """没有待审项了，就把消息标成"审核完成"；又被改回待审则退回 extracted。"""
    message = repo.get_message(message_id)
    if message is None:
        return
    statuses = [entity.review_status for entity in repo.list_entities(message_id)]
    statuses += [relation.review_status for relation in repo.list_relations(message_id)]
    if not statuses:
        return
    pending = any(status is ReviewStatus.needs_review for status in statuses)
    target = MessageStatus.extracted if pending else MessageStatus.reviewed
    if message.status is not target:
        repo.set_message_status(message_id, target)


@dataclass(frozen=True)
class ReviewSummary:
    entity_total: int
    entity_pending: int
    entity_approved: int
    entity_rejected: int
    relation_total: int
    relation_pending: int
    relation_approved: int
    relation_rejected: int

    @property
    def pending(self) -> int:
        return self.entity_pending + self.relation_pending

    @property
    def progress(self) -> float:
        total = self.entity_total + self.relation_total
        if total == 0:
            return 0.0
        return (total - self.pending) / total


def summarize(repo: Repository) -> ReviewSummary:
    counts = repo.review_counts()
    return ReviewSummary(
        entity_total=sum(
            counts[key] for key in ("entity_needs_review", "entity_approved", "entity_rejected")
        ),
        entity_pending=counts["entity_needs_review"],
        entity_approved=counts["entity_approved"],
        entity_rejected=counts["entity_rejected"],
        relation_total=sum(
            counts[key] for key in ("relation_needs_review", "relation_approved", "relation_rejected")
        ),
        relation_pending=counts["relation_needs_review"],
        relation_approved=counts["relation_approved"],
        relation_rejected=counts["relation_rejected"],
    )


def pending_messages(repo: Repository) -> list[str]:
    """还有待审项的消息 id（按导入时间倒序）。"""
    progress = repo.message_review_progress()
    messages = repo.list_messages()
    return [message.id for message in messages if progress.get(message.id, {}).get("pending", 0) > 0]


def recent_events(repo: Repository, limit: int = 12) -> list[str]:
    """把事件流翻成一句句中文，直接可以贴到界面上。"""
    lines: list[str] = []
    for event in repo.list_events(limit):
        target = TARGET_ZH.get(event.target_type, event.target_type.value)
        action = ACTION_ZH.get(event.action, event.action.value)
        stamp = _fmt(event.created_at)
        detail = event.note or (
            f"{event.before_text} → {event.after_text}" if event.after_text else ""
        )
        lines.append(f"{stamp} · {action}{target}" + (f" · {detail}" if detail else ""))
    return lines


def _fmt(value: datetime) -> str:
    return value.astimezone().strftime("%m-%d %H:%M")
