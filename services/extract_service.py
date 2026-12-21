"""AI 自动提取：一条消息 → 一批候选实体与候选关系。

这一层只做"调模型 + 落库 + 记录问题"，**不做审核**。
模型的输出先过 `core.validation` 的确定性校验（引文是否出自原文、关系端点是否存在），
再写进候选表——这样审核页看到的每一条都已经被机器挑过一遍。

失败也要留痕：`extraction` 表里会有一条 `status=failed` 的记录，
界面上能说清"这条为什么没抽出来"，而不是只弹一个红字。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence
from uuid import uuid4

from core.enums import (
    ActorType,
    Channel,
    EntityType,
    EventAction,
    LlmMode,
    MessageStatus,
    RelationType,
    ReviewStatus,
    TargetType,
)
from core.ids import new_id, utcnow
from core.llm_io import ExtractOut
from core.schemas import CandidateEntity, CandidateRelation, Extraction, Message, ReviewEvent
from core.validation import ExtractionDraft, issue_rows, validate_extraction
from services.errors import ServiceError
from services.llm_client import LlmError
from storage.repository import Repository

MODULE = "extract"
CHANNEL_LABEL: dict[Channel, str] = {
    Channel.paste: "粘贴",
    Channel.file: "文件",
    Channel.batch: "批量粘贴",
    Channel.demo: "演示",
    Channel.manual: "手动",
}


@dataclass(frozen=True)
class ExtractResult:
    extraction: Extraction
    entities: tuple[CandidateEntity, ...]
    relations: tuple[CandidateRelation, ...]
    issues: tuple[dict[str, str], ...]

    @property
    def ok(self) -> bool:
        return self.extraction.status == "ok"


def _local_sent(message: Message) -> str:
    if message.sent_at is None:
        return "（未提供）"
    return message.sent_at.astimezone().strftime("%Y-%m-%d %H:%M")


def _extract_extra(message: Message, max_entities: int) -> dict[str, str]:
    return {
        "title": message.title or "（未命名消息）",
        "channel_label": CHANNEL_LABEL.get(message.channel, "粘贴"),
        "sender": message.sender or "（未提供）",
        "sent_at": _local_sent(message),
        "message_text": message.raw_text,
        "focus": message.note or "（本次没有额外要求）",
        # 上限由设置页决定：不是所有消息都值得抽到 30 条，短消息给太多额度
        # 只会让模型硬凑。
        "max_entities": str(max_entities),
    }


def _build_entities(
    draft: ExtractionDraft, *, extraction_id: str, message_id: str
) -> list[CandidateEntity]:
    now = utcnow()
    entities: list[CandidateEntity] = []
    for seq, item in enumerate(draft.entities, start=1):
        entities.append(
            CandidateEntity(
                id=new_id("entity"),
                extraction_id=extraction_id,
                message_id=message_id,
                seq=seq,
                name=item.name,
                etype=EntityType(item.etype),
                aliases=item.aliases,
                description=item.description,
                evidence=item.evidence,
                confidence=item.confidence,
                review_status=ReviewStatus.needs_review,
                created_at=now,
                updated_at=now,
            )
        )
    return entities


def _build_relations(
    draft: ExtractionDraft, entities: Sequence[CandidateEntity], *, extraction_id: str, message_id: str
) -> list[CandidateRelation]:
    by_name = {entity.name: entity for entity in entities}
    now = utcnow()
    relations: list[CandidateRelation] = []
    for seq, item in enumerate(draft.relations, start=1):
        left = by_name.get(item.from_name)
        right = by_name.get(item.to_name)
        if left is None or right is None or left.id == right.id:
            continue
        relations.append(
            CandidateRelation(
                id=new_id("relation"),
                extraction_id=extraction_id,
                message_id=message_id,
                seq=seq,
                from_id=left.id,
                to_id=right.id,
                rtype=RelationType(item.rtype),
                description=item.description,
                evidence=item.evidence,
                confidence=item.confidence,
                review_status=ReviewStatus.needs_review,
                created_at=now,
                updated_at=now,
            )
        )
    return relations


def _record_event(repo: Repository, message_id: str, action: EventAction, note: str) -> None:
    repo.add_event(
        ReviewEvent(
            id=new_id("review"),
            target_type=TargetType.message,
            target_id=message_id,
            action=action,
            after_status=MessageStatus.extracted.value,
            actor_type=ActorType.ai,
            actor_label="model",
            note=note[:300],
            created_at=utcnow(),
        )
    )


def extract_message(
    repo: Repository,
    message: Message,
    llm,
    *,
    max_entities: int = 30,
    strict_quotes: bool = True,
) -> ExtractResult:
    """对一条消息跑一次提取。异常统一收敛成 `ServiceError`（界面直接显示中文）。

    `max_entities` / `strict_quotes` 来自设置页，默认值与 `services/preferences.py`
    的推荐设置一致（严格引文默认开）；不传也能跑，测试与脚本不必先读偏好。
    """
    key = f"extract-{message.id}-{uuid4().hex[:8]}"
    try:
        run = llm.generate_json(
            MODULE,
            out_model=ExtractOut,
            idempotency_key=key,
            extra=_extract_extra(message, max_entities),
        )
    except LlmError as exc:
        failed = Extraction(
            id=new_id("extraction"),
            message_id=message.id,
            model_name=getattr(exc.meta, "model_name", ""),
            llm_mode=LlmMode(getattr(exc.meta, "mode", "mock")),
            prompt_version=getattr(exc.meta, "prompt_version", ""),
            status="failed",
            error=exc.message_zh[:300],
            attempts=min(5, max(1, len(exc.attempts) or 1)),
            created_at=utcnow(),
        )
        repo.add_extraction(failed)
        raise ServiceError(
            f"这条消息没抽出来：{exc.message_zh}",
            error_class=exc.error_class,
            detail=exc.detail,
        ) from exc

    payload = run.data
    assert isinstance(payload, ExtractOut)
    draft = validate_extraction(payload, message.raw_text, strict_quotes=strict_quotes)

    extraction = Extraction(
        id=new_id("extraction"),
        message_id=message.id,
        model_name=run.model_name,
        llm_mode=LlmMode(run.mode),
        prompt_version=run.prompt_version,
        entity_count=len(draft.entities),
        relation_count=len(draft.relations),
        status="ok",
        summary=draft.summary,
        attempts=min(5, max(1, len(run.attempts))),
        latency_ms=run.elapsed_ms,
        created_at=utcnow(),
    )
    entities = _build_entities(draft, extraction_id=extraction.id, message_id=message.id)
    relations = _build_relations(
        draft, entities, extraction_id=extraction.id, message_id=message.id
    )

    rows = []
    now = utcnow()
    for item in issue_rows(draft.issues, message.id):
        rows.append({**item, "id": new_id("issue"), "created_at": now})
    # 清旧候选、记留痕、写候选、写问题、改状态，五步合成一个事务：
    # 拆开的话任何一步失败都会留下"旧候选已删、新候选没写"的空消息。
    repo.replace_extraction(
        extraction,
        entities,
        relations,
        rows,
        status=MessageStatus.extracted,
    )
    _record_event(
        repo,
        message.id,
        EventAction.extracted,
        f"{extraction.model_name or 'model'} 抽出 {len(entities)} 个实体、{len(relations)} 条关系",
    )

    return ExtractResult(
        extraction=extraction,
        entities=tuple(entities),
        relations=tuple(relations),
        issues=tuple(
            {"code": item.code.value, "detail": item.detail} for item in draft.issues
        ),
    )


def extract_many(
    repo: Repository,
    messages: Sequence[Message],
    llm,
    *,
    max_entities: int = 30,
    strict_quotes: bool = True,
    on_progress: Callable[[int, int, Message], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[list[ExtractResult], list[tuple[Message, str]]]:
    """批量提取。单条失败不打断整批——返回失败清单，让界面逐条说清原因。

    `should_stop` 是给后台任务用的：每开始下一条之前问一次，True 就收尾返回。
    已经在飞的那一次请求不打断——它跑完就存进来，比丢掉强。
    """
    results: list[ExtractResult] = []
    failures: list[tuple[Message, str]] = []
    total = len(messages)
    for index, message in enumerate(messages, start=1):
        if should_stop is not None and should_stop():
            break
        try:
            results.append(
                extract_message(
                    repo, message, llm, max_entities=max_entities, strict_quotes=strict_quotes
                )
            )
        except ServiceError as exc:
            failures.append((message, exc.message_zh))
        if on_progress is not None:
            on_progress(index, total, message)
    return results, failures
