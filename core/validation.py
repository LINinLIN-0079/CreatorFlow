"""事实与来源校验（01 §7）：纯函数，不碰数据库、不碰网络。

这是整个项目最该被单独测的部分，因为它是"引用可追溯"的唯一实现处：
- 模型给的 `source_id` 先做格式检查，再查项目里到底有没有这条资料；
- 查不到的不写 `claim_source`（数据库外键也会兜底），但**必须留一条 issue**，
  并且在 UI/导出里保留原文标记——不能悄悄把用户看到的内容改掉；
- 状态一律 `needs_review`：来源已关联 ≠ 事实已确认（需求书 §7）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence

from core.enums import ClaimKind, IssueCode, LinkStatus, ReviewStatus
from core.ids import new_id, utcnow
from core.llm_io import ClaimOut
from core.schemas import Claim, ClaimSource, ValidationIssue

SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_DEDUPE_STRIP = re.compile(r"[。．.!！?？]+$")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class ValidationResult:
    claims: tuple[Claim, ...]
    links: tuple[ClaimSource, ...]
    issues: tuple[ValidationIssue, ...]
    duplicates_merged: int = 0

    @property
    def stats(self) -> dict[str, int]:
        fact = [c for c in self.claims if c.claim_kind is not ClaimKind.missing_info]
        with_source = [c for c in fact if c.validated_source_ids]
        return {
            "fact_claims": len(fact),
            "with_valid_source": len(with_source),
            "without_source": len(fact) - len(with_source),
            "pending": sum(1 for c in self.claims if c.review_status is ReviewStatus.needs_review),
            "duplicates_merged": self.duplicates_merged,
        }


def normalize_source_ids(raw: Iterable[str]) -> list[str]:
    """去空白、去重、保序；比较用 casefold，但保留登记时的原样大小写。"""
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        cleaned = str(item).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def _issue(
    project_id: str,
    content_id: str,
    code: IssueCode,
    *,
    claim_id: str | None = None,
    source_id: str = "",
    detail: str = "",
) -> ValidationIssue:
    return ValidationIssue(
        id=new_id("issue"),
        project_id=project_id,
        content_id=content_id,
        claim_id=claim_id,
        code=code,
        source_id=source_id,
        detail=detail[:300],
        created_at=utcnow(),
    )


def validate_source_ids(
    project_id: str,
    content_id: str,
    claims: Sequence[Claim],
    known_source_ids: Iterable[str],
) -> tuple[list[Claim], list[ClaimSource], list[ValidationIssue]]:
    """步骤 1–4：归一化 → 格式 → 存在性 → 关联写入。"""
    known = {item.casefold(): item for item in known_source_ids}
    out_claims: list[Claim] = []
    links: list[ClaimSource] = []
    issues: list[ValidationIssue] = []

    for claim in claims:
        candidates = normalize_source_ids(claim.candidate_source_ids)
        validated: list[str] = []
        for source_id in candidates:
            if not SOURCE_ID_RE.match(source_id):
                issues.append(
                    _issue(
                        project_id,
                        content_id,
                        IssueCode.source_id_malformed,
                        claim_id=claim.id,
                        source_id=source_id[:32],
                        detail="source_id 只能由字母、数字、下划线、短横线组成",
                    )
                )
                continue
            canonical = known.get(source_id.casefold())
            if canonical is None:
                issues.append(
                    _issue(
                        project_id,
                        content_id,
                        IssueCode.source_id_not_found,
                        claim_id=claim.id,
                        source_id=source_id,
                        detail="项目资料中不存在该来源，已从关联中移除",
                    )
                )
                continue
            validated.append(canonical)
            links.append(
                ClaimSource(
                    claim_id=claim.id,
                    project_id=project_id,
                    source_id=canonical,
                    link_status=LinkStatus.validated,
                    created_at=utcnow(),
                )
            )

        if not validated and claim.claim_kind is not ClaimKind.missing_info:
            issues.append(
                _issue(
                    project_id,
                    content_id,
                    IssueCode.claim_without_source,
                    claim_id=claim.id,
                    detail="该主张没有任何可追溯来源，保持待核实",
                )
            )

        updated = claim.model_copy(
            update={
                "candidate_source_ids": candidates,
                "validated_source_ids": validated,
                "updated_at": utcnow(),
            }
        )
        out_claims.append(updated)
    return out_claims, links, issues


def dedupe_key(text: str) -> str:
    return _DEDUPE_STRIP.sub("", _WHITESPACE.sub("", text)).casefold()


def dedupe_claims(
    project_id: str,
    content_id: str,
    claims: Sequence[Claim],
    links: Sequence[ClaimSource],
) -> tuple[list[Claim], list[ClaimSource], list[ValidationIssue], int]:
    """步骤 5：同一条内容内按去空白/去尾标点后的文本合并，保留 seq 最小者。"""
    kept: list[Claim] = []
    index_of: dict[str, int] = {}
    merged_texts: dict[str, list[str]] = {}
    removed_ids: set[str] = set()

    for claim in sorted(claims, key=lambda item: item.seq):
        key = dedupe_key(claim.text)
        if key in index_of:
            target = index_of[key]
            merged = kept[target]
            extra = [sid for sid in claim.validated_source_ids if sid not in merged.validated_source_ids]
            kept[target] = merged.model_copy(
                update={
                    "candidate_source_ids": list(
                        dict.fromkeys([*merged.candidate_source_ids, *claim.candidate_source_ids])
                    ),
                    "validated_source_ids": [*merged.validated_source_ids, *extra],
                    "updated_at": utcnow(),
                }
            )
            removed_ids.add(claim.id)
            merged_texts.setdefault(key, []).append(claim.text)
            continue
        index_of[key] = len(kept)
        kept.append(claim)

    new_links: list[ClaimSource] = []
    seen: set[tuple[str, str, str]] = set()
    alias = {}
    for claim in claims:
        if claim.id in removed_ids:
            alias[claim.id] = kept[index_of[dedupe_key(claim.text)]].id
    for link in links:
        target_claim = alias.get(link.claim_id, link.claim_id)
        if target_claim != link.claim_id:
            link = link.model_copy(update={"claim_id": target_claim})
        key = (link.claim_id, link.project_id, link.source_id)
        if key in seen:
            continue
        seen.add(key)
        new_links.append(link)

    issues = [
        _issue(
            project_id,
            content_id,
            IssueCode.duplicate_claim_merged,
            claim_id=kept[index_of[key]].id,
            detail="；".join(texts)[:300],
        )
        for key, texts in merged_texts.items()
    ]
    return kept, new_links, issues, len(removed_ids)


def adjudicate_review_status(
    project_id: str, content_id: str, claims: Sequence[Claim]
) -> tuple[list[Claim], list[ValidationIssue]]:
    """步骤 6：状态只由程序定。空白文本 → rejected，其余一律 needs_review。"""
    out: list[Claim] = []
    issues: list[ValidationIssue] = []
    for claim in claims:
        if not claim.text.strip():
            out.append(claim.model_copy(update={"review_status": ReviewStatus.rejected, "updated_at": utcnow()}))
            issues.append(
                _issue(
                    project_id,
                    content_id,
                    IssueCode.empty_model_field,
                    claim_id=claim.id,
                    detail="模型给出的主张文本为空，已标为 rejected",
                )
            )
            continue
        out.append(claim.model_copy(update={"review_status": ReviewStatus.needs_review, "updated_at": utcnow()}))
    return out, issues


def claims_from_model(
    project_id: str, content_id: str, outs: Sequence[ClaimOut]
) -> list[Claim]:
    """把模型输出转成待校验的 Claim：序列号按出现顺序，状态先占 needs_review。"""
    now = utcnow()
    claims: list[Claim] = []
    for seq, out in enumerate(outs, start=1):
        claims.append(
            Claim(
                id=new_id("claim"),
                content_id=content_id,
                seq=seq,
                text=out.text,
                evidence_text=out.evidence_text,
                claim_kind=out.claim_kind,
                review_status=ReviewStatus.needs_review,
                candidate_source_ids=normalize_source_ids(out.candidate_source_ids),
                validated_source_ids=[],
                created_at=now,
                updated_at=now,
            )
        )
    return claims


def run_validation(
    project_id: str,
    content_id: str,
    outs: Sequence[ClaimOut],
    known_source_ids: Iterable[str],
) -> ValidationResult:
    """把步骤 1–6 串起来；`regrade_content()` 复用同一条路径。"""
    claims = claims_from_model(project_id, content_id, outs)
    claims, links, issues = validate_source_ids(project_id, content_id, claims, known_source_ids)
    claims, links, dedupe_issues, merged = dedupe_claims(project_id, content_id, claims, links)
    claims, status_issues = adjudicate_review_status(project_id, content_id, claims)
    return ValidationResult(
        claims=tuple(claims),
        links=tuple(links),
        issues=tuple([*issues, *dedupe_issues, *status_issues]),
        duplicates_merged=merged,
    )
