"""编辑保存后，把正文里"还没被主张覆盖"的句子重新抽成待核实主张。

为什么单独一轮（F-06 后半）：改稿时人常顺手补一句事实——门票、开放时间、地址——
如果只沿用旧主张，这些新句子就完全绕过了人工核实，导出时看起来却"都核对过了"。
本模块只做三件事：把新正文交给模型抽句、去掉与已有主张重复的、把剩下的落成
``needs_review``。它**不改正文、不改已有主张的状态、也不会替人下结论**；
抽取失败时返回错误摘要，保存本身已经成功，不因此回滚。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from core.enums import ActorType, ClaimKind, EventAction, LinkStatus, ReviewStatus, TargetType
from core.ids import new_id, utcnow
from core.llm_io import ClaimExtractOut
from core.schemas import Claim, ClaimSource, ContentDraft, Project, ReviewEvent, SourceDocument

MODULE = "claim_extract"
MAX_NEW_CLAIMS = 12

# 与 review_service 的比较口径保持一致：空白与成对引号不算"内容不同"。
_IGNORABLE = " \t\r\n\u3000\"'“”‘’「」『』"

NEW_CLAIM_NOTE = "正文编辑后重新抽取，需人工核实"


@dataclass(frozen=True, slots=True)
class RecheckSummary:
    """抽取结果摘要。``error`` 非空表示这次没抽成，界面应如实告诉人。"""

    extracted: int = 0
    added: int = 0
    skipped: int = 0
    error: str | None = None
    claims: tuple[Claim, ...] = ()


def _normalized(text: str) -> str:
    return "".join(ch for ch in text if ch not in _IGNORABLE)


def _covered(text: str, existing: Sequence[str]) -> bool:
    """包含即算覆盖：模型抄的长句里若已含旧主张，重复落库只会制造噪声。"""
    norm = _normalized(text)
    if not norm:
        return True
    return any(norm in item or item in norm for item in existing if item)


def _existing_block(claims: Sequence[Claim]) -> str:
    lines = [f"{index}. {claim.text}" for index, claim in enumerate(claims, start=1)]
    return "\n".join(lines) if lines else "（无）"


def recheck_after_edit(
    content: ContentDraft,
    *,
    repo,
    llm,
    project: Project,
    sources: Sequence[SourceDocument],
) -> RecheckSummary:
    """对编辑后的正文重新抽取主张；返回摘要而不抛异常（保存已完成）。"""
    from services.llm_client import LlmError  # 局部导入，避免服务层启动期互相拖重

    body = content.body.strip()
    if not body:
        return RecheckSummary()

    existing = repo.claims_for_content(content.id)
    known = {source.source_id for source in sources}

    try:
        result = llm.generate_json(
            MODULE,
            out_model=ClaimExtractOut,
            project=project,
            sources=list(sources),
            idempotency_key=f"claim_extract:{content.id}:{utcnow().isoformat()}",
            content_type=content.content_type,
            extra={
                "body_block": body,
                "existing_block": _existing_block(existing),
            },
        )
    except LlmError as exc:
        return RecheckSummary(error=exc.message_zh)

    extracted = list(result.data.claims)
    existing_norms = [_normalized(claim.text) for claim in existing]
    new_claims: list[Claim] = []
    new_links: list[ClaimSource] = []
    skipped = 0
    seq = max((claim.seq for claim in existing), default=0)
    now = utcnow()

    for item in extracted:
        if _covered(item.text, existing_norms + [_normalized(claim.text) for claim in new_claims]):
            skipped += 1
            continue
        seq += 1
        claim_id = new_id("claim")
        # 候选来源只保留本项目真实存在的编号；候选 ≠ 已核实，状态仍是 needs_review。
        candidates = [sid for sid in item.candidate_source_ids if sid in known]
        new_claims.append(
            Claim(
                id=claim_id,
                content_id=content.id,
                seq=seq,
                text=item.text,
                evidence_text=item.evidence_text,
                claim_kind=item.claim_kind if item.claim_kind is not None else ClaimKind.factual,
                review_status=ReviewStatus.needs_review,
                candidate_source_ids=candidates,
                validated_source_ids=[],
                reviewer_note=NEW_CLAIM_NOTE,
                created_at=now,
                updated_at=now,
            )
        )
        for source_id in candidates:
            new_links.append(
                ClaimSource(
                    claim_id=claim_id,
                    project_id=content.project_id,
                    source_id=source_id,
                    link_status=LinkStatus.candidate,
                    created_at=now,
                )
            )
        if len(new_claims) >= MAX_NEW_CLAIMS:
            break

    if not new_claims:
        return RecheckSummary(extracted=len(extracted), added=0, skipped=skipped)

    repo.add_claims(new_claims, new_links)
    for claim in new_claims:
        # 让时间线能回答"这条主张是哪来的"——它既不是人写的，也不是生成时带的。
        repo.add_event(
            ReviewEvent(
                id=new_id("review"),
                project_id=content.project_id,
                target_type=TargetType.claim,
                target_id=claim.id,
                target_version=content.version,
                action=EventAction.generated,
                actor_type=ActorType.ai,
                actor_label="ai",
                note="正文编辑后重新抽取",
                created_at=now,
            )
        )
    return RecheckSummary(
        extracted=len(extracted),
        added=len(new_claims),
        skipped=skipped,
        claims=tuple(new_claims),
    )
