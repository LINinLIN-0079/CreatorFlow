"""人工审核与人工编辑的唯一入口。

需求书 §7 的三条红线在这里落地：

1. 只有 ``ActorType.human`` 能改 ``review_status``——模型与系统一律抛
   :class:`HumanConfirmationRequired`，这是程序级硬拦，不是提示词里的叮嘱。
2. 「来源已关联」不等于「事实已确认」：本模块从不因为 ``claim_source`` 有记录
   就把状态提升成已确认，状态只随着人的一次点击改变。
3. 每次状态变化、每次新版本都写一条 ``review_event``，能回答
   「谁、什么时候、把哪条从什么改成了什么、备注是什么」。

UI 只允许调用这里的函数，不允许直接碰 ``repository.set_claim_status()``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from core.enums import ActorType, ClaimKind, EventAction, LinkStatus, ReviewStatus, TargetType
from core.ids import new_id, utcnow
from core.schemas import Claim, ClaimSource, ContentDraft, ReviewEvent
from services.errors import ServiceError

__all__ = [
    "DEFAULT_ACTOR_LABEL",
    "EditResult",
    "HumanConfirmationRequired",
    "ReviewSummary",
    "ReviewError",
    "edit_content",
    "mark_claim",
    "review_summary",
]

DEFAULT_ACTOR_LABEL = "local_user"

# 事件里存正文前 8000 字符：足够看清改了什么，又不至于把一条事件写成全文副本。
TEXT_LIMIT = 8000

_STATUS_ZH: dict[ReviewStatus, str] = {
    ReviewStatus.needs_review: "待核实",
    ReviewStatus.human_confirmed: "已人工确认",
    ReviewStatus.rejected: "已驳回",
}

# F-07：没有已核实来源的事实/推断主张，不允许被点成「已人工确认」。
NO_VALIDATED_SOURCE_MSG = "这条主张还没有已核实的来源，先补来源或驳回"

# F-06：正文改写后主张原文消失时，追加在审核备注后面的一句说明。
REWRITE_NOTE = "正文已改写，请重新核对"

# 比较主张文本与正文时忽略的字符：空白与成对引号（中英文都算）。
_IGNORABLE = " \t\r\n\u3000\"'“”‘’「」『』"


def _normalized(text: str) -> str:
    """去掉空白与成对引号后再比较，避免换行/排版差异被当成「内容被删」。"""
    return "".join(ch for ch in text if ch not in _IGNORABLE)


def _note_with_rewrite(note: str) -> str:
    """在旧备注后面补一句「正文已改写」，保留人之前写过的判断理由。"""
    return f"{note}；{REWRITE_NOTE}" if note else REWRITE_NOTE


# 允许的人工流转。needs_review 是必经态；确认与驳回之间可以互相改判。
# 刻意不允许「自己指向自己」以外的任意跳变，也不允许绕过 needs_review。
_ALLOWED: dict[ReviewStatus, frozenset[ReviewStatus]] = {
    ReviewStatus.needs_review: frozenset(
        {ReviewStatus.human_confirmed, ReviewStatus.rejected}
    ),
    ReviewStatus.human_confirmed: frozenset({ReviewStatus.rejected}),
    ReviewStatus.rejected: frozenset({ReviewStatus.human_confirmed}),
}


class HumanConfirmationRequired(ServiceError):
    """非人类 actor 试图写审核状态。"""


class ReviewError(ServiceError):
    """人工操作本身不合法（比如不存在的状态流转）。"""


def _require_human(actor: ActorType | str) -> ActorType:
    """所有写操作的第一个动作：确认调用方是人。"""
    try:
        actor_type = ActorType(actor)
    except ValueError as exc:  # 传进来一个乱七八糟的字符串
        raise HumanConfirmationRequired(
            "审核状态只能由人工确认，模型与系统无权写入",
            detail=f"未知 actor：{actor!r}",
        ) from exc
    if actor_type is not ActorType.human:
        raise HumanConfirmationRequired(
            "审核状态只能由人工确认，模型与系统无权写入",
            detail=f"actor={actor_type.value}",
        )
    return actor_type


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text[:TEXT_LIMIT]


def _add_event(
    repo,
    *,
    project_id: str,
    target_type: TargetType,
    target_id: str,
    action: EventAction,
    actor: ActorType,
    actor_label: str,
    target_version: int | None = None,
    before_status: str | None = None,
    after_status: str | None = None,
    before_text: str | None = None,
    after_text: str | None = None,
    note: str = "",
) -> ReviewEvent:
    event = ReviewEvent(
        id=new_id("review"),
        project_id=project_id,
        target_type=target_type,
        target_id=target_id,
        target_version=target_version,
        action=action,
        before_status=before_status,
        after_status=after_status,
        before_text=_clip(before_text),
        after_text=_clip(after_text),
        actor_type=actor,
        actor_label=actor_label or DEFAULT_ACTOR_LABEL,
        note=note,
        created_at=utcnow(),
    )
    return repo.add_event(event)


def _project_of_claim(repo, claim: Claim) -> str:
    content = repo.get_content(claim.content_id)
    if content is None:  # pragma: no cover - 外键保证不会发生
        raise ReviewError("找不到这条主张所属的内容草稿", detail=claim.content_id)
    return content.project_id


def mark_claim(
    claim_id: str,
    status: ReviewStatus | str,
    *,
    repo,
    actor: ActorType | str = ActorType.human,
    note: str = "",
    actor_label: str = DEFAULT_ACTOR_LABEL,
) -> Claim:
    """把一条主张标成「已人工确认」或「已驳回」。

    - 非 human 的 actor 在第一步就被拒（:class:`HumanConfirmationRequired`）。
    - 状态没变化时是幂等的：不写第二条重复事件；但补备注会单独留痕。
    - F-07：没有「已核实来源」的事实/推断主张不能确认——驳回始终允许；
      ``missing_info`` 本来就是「资料不足、待补」，确认它是在记录缺口，放行。
    - 非法流转抛 :class:`ReviewError`。
    """
    actor_type = _require_human(actor)

    claim = repo.get_claim(claim_id)
    if claim is None:
        raise ReviewError("主张不存在，可能已被删除；请刷新页面", detail=claim_id)

    try:
        target = ReviewStatus(status)
    except ValueError as exc:
        raise ReviewError(
            "不支持的状态值", detail=f"status={status!r}"
        ) from exc

    project_id = _project_of_claim(repo, claim)
    before = claim.review_status

    if target is before:
        # 幂等：同状态重复点击不产生重复事件，只允许更新备注。
        if note and note != claim.reviewer_note:
            updated = repo.set_claim_status(claim_id, target, note=note)
            _add_event(
                repo,
                project_id=project_id,
                target_type=TargetType.claim,
                target_id=claim_id,
                action=EventAction.marked_reviewed,
                actor=actor_type,
                actor_label=actor_label,
                before_status=str(before),
                after_status=str(target),
                note=note,
            )
            return updated
        return claim

    if (
        target is ReviewStatus.human_confirmed
        and claim.claim_kind != ClaimKind.missing_info
        and not claim.validated_source_ids
    ):
        # 没有已核实来源就点「确认」，等于把一个未经核对的数字盖了章；
        # 这里硬拦，而不是只在前端把按钮置灰。
        raise ReviewError(NO_VALIDATED_SOURCE_MSG, detail=claim_id)

    if target not in _ALLOWED[before]:
        raise ReviewError(
            f"不允许从「{_STATUS_ZH[before]}」改为「{_STATUS_ZH[target]}」",
            detail=f"{before.value} -> {target.value}",
        )

    updated = repo.set_claim_status(claim_id, target, note=note or None)
    _add_event(
        repo,
        project_id=project_id,
        target_type=TargetType.claim,
        target_id=claim_id,
        action=EventAction.marked_reviewed,
        actor=actor_type,
        actor_label=actor_label,
        before_status=str(before),
        after_status=str(target),
        note=note,
    )
    return updated


@dataclass(frozen=True, slots=True)
class EditResult:
    """一次人工编辑的结果：新版本 + 随版本复制过去的主张 + 留痕事件。"""

    content: ContentDraft
    claims: tuple[Claim, ...]
    event: ReviewEvent
    # F-06 后半：正文变了且传了 llm 时，编辑后重新抽取的摘要（含失败原因）。
    recheck: object | None = None


def edit_content(
    content_id: str,
    *,
    repo,
    body: str,
    title: str | None = None,
    structured_sections: dict | None = None,
    actor: ActorType | str = ActorType.human,
    note: str = "",
    actor_label: str = DEFAULT_ACTOR_LABEL,
    llm=None,
) -> EditResult:
    """人工修改正文，产生**新版本**（旧版本原样保留，可回溯）。

    主张会随版本复制：文本没变的主张沿用原来的审核状态与备注——
    人已经做过的判断不该因为改了一句旁白就被静默重置；
    真要重判，由人再点一次。

    F-06：若新正文里已经找不到某条主张的原文（比较时忽略空白与成对引号），
    说明这条主张的「依据」可能已经作废——把它的审核状态退回 ``needs_review``、
    在备注里追加「正文已改写，请重新核对」，并单独写一条 claim 级 ``edited``
    事件（before/after 状态可追）。本来就在 ``needs_review`` 的主张没有人的
    判断可丢，保持原样，不制造噪声事件。

    F-06 后半：正文真的改了且传了 ``llm`` 时，保存成功后把新正文再交给模型
    抽一遍主张，新句子落成 ``needs_review``（最多 12 条）。抽取失败只回填
    ``recheck.error``，**不回滚这次保存**，也不会因此拒绝人的编辑。
    """
    actor_type = _require_human(actor)

    old = repo.get_content(content_id)
    if old is None:
        raise ReviewError("内容不存在，可能已被删除；请刷新页面", detail=content_id)

    if not body or not body.strip():
        raise ReviewError("正文不能为空")
    if len(body) > 20_000:
        raise ReviewError(f"正文过长：{len(body)} 字符，上限 20000")

    sections = dict(old.structured_sections if structured_sections is None else structured_sections)
    new_title = (title or old.title).strip()
    if not new_title:
        raise ReviewError("标题不能为空")

    now = utcnow()
    version = repo.next_content_version(old.project_id, old.content_type)
    draft = ContentDraft(
        id=new_id("content"),
        project_id=old.project_id,
        version=version,
        content_type=old.content_type,
        title=new_title,
        body=body,
        structured_sections=sections,
        strategy_id=old.strategy_id,
        prompt_run_id=old.prompt_run_id,
        created_at=now,
    )

    claims: list[Claim] = []
    links: list[ClaimSource] = []
    reset_claims: list[tuple[Claim, Claim]] = []
    norm_body = _normalized(body)
    for source_claim in repo.claims_for_content(content_id):
        norm_text = _normalized(source_claim.text)
        # 整条都是引号/空白的主张开不出可比文本，按「仍在正文里」处理，不误伤。
        still_present = not norm_text or norm_text in norm_body
        status = source_claim.review_status
        note_text = source_claim.reviewer_note
        if not still_present and status is not ReviewStatus.needs_review:
            status = ReviewStatus.needs_review
            note_text = _note_with_rewrite(note_text)
        copied = Claim(
            id=new_id("claim"),
            content_id=draft.id,
            seq=source_claim.seq,
            text=source_claim.text,
            evidence_text=source_claim.evidence_text,
            claim_kind=source_claim.claim_kind,
            review_status=status,
            candidate_source_ids=[],
            validated_source_ids=[],
            reviewer_note=note_text,
            created_at=now,
            updated_at=now,
        )
        claims.append(copied)
        if status is not source_claim.review_status:
            reset_claims.append((source_claim, copied))
        for link in repo.claim_links(source_claim.id):
            links.append(
                ClaimSource(
                    claim_id=copied.id,
                    project_id=draft.project_id,
                    source_id=link.source_id,
                    link_status=link.link_status,
                    created_at=now,
                )
            )

    # 同 content_service：版本冲突重试后以真正落库的版本为准，
    # 否则事件里的 target_version 会指向一个不存在的版本。
    persisted = repo.add_content_bundle(draft, claims, links, ())
    event = _add_event(
        repo,
        project_id=persisted.project_id,
        target_type=TargetType.content,
        target_id=persisted.id,
        action=EventAction.edited,
        actor=actor_type,
        actor_label=actor_label,
        target_version=persisted.version,
        before_text=old.body,
        after_text=persisted.body,
        note=note,
    )
    for old_claim, new_claim in reset_claims:
        # 单独记在 claim 上：以后能回答「这条为什么从已确认退回待核实」。
        _add_event(
            repo,
            project_id=persisted.project_id,
            target_type=TargetType.claim,
            target_id=new_claim.id,
            action=EventAction.edited,
            actor=actor_type,
            actor_label=actor_label,
            target_version=persisted.version,
            before_status=str(old_claim.review_status),
            after_status=str(new_claim.review_status),
            note=REWRITE_NOTE,
        )
    recheck = None
    if llm is not None and _normalized(body) != _normalized(old.body):
        # 局部导入：review_service 是 UI 的入口，claim_recheck 依赖 llm_client，
        # 放到模块顶层会把 httpx 一起拉进每次 import review_service 的路径。
        from services.claim_recheck_service import recheck_after_edit

        project = repo.get_project(persisted.project_id)
        if project is not None:
            recheck = recheck_after_edit(
                persisted,
                repo=repo,
                llm=llm,
                project=project,
                sources=repo.list_sources(persisted.project_id),
            )
            if recheck.added:
                claims = repo.claims_for_content(persisted.id)
    return EditResult(
        content=persisted, claims=tuple(claims), event=event, recheck=recheck
    )


@dataclass(frozen=True, slots=True)
class ReviewSummary:
    """一个内容版本的审核进度，给导出页与首页用。"""

    project_id: str
    key: str  # 例如 social_post@2
    content_id: str
    content_type: str
    version: int
    title: str
    pending: int
    confirmed: int
    rejected: int
    total: int

    @property
    def all_reviewed(self) -> bool:
        return self.total > 0 and self.pending == 0


def review_summary(repo, project_id: str) -> list[ReviewSummary]:
    """按内容版本汇总审核进度（最新的排前面）。"""
    counts = repo.pending_counts(project_id)
    rows: list[ReviewSummary] = []
    for content in repo.list_contents(project_id):
        key = f"{content.content_type}@{content.version}"
        stat = counts.get(key, {"pending": 0, "confirmed": 0, "rejected": 0, "total": 0})
        rows.append(
            ReviewSummary(
                project_id=project_id,
                key=key,
                content_id=content.id,
                content_type=str(content.content_type),
                version=content.version,
                title=content.title,
                pending=stat.get("pending", 0),
                confirmed=stat.get("confirmed", 0),
                rejected=stat.get("rejected", 0),
                total=stat.get("total", 0),
            )
        )
    rows.sort(key=lambda r: (r.content_type, -r.version))
    return rows


def links_by_claim(repo, claims: Iterable[Claim]) -> dict[str, list[ClaimSource]]:
    """给 UI 用：一次取回一批主张的来源关联，避免逐条查询。"""
    return {claim.id: repo.claim_links(claim.id) for claim in claims}
