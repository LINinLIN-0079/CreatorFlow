"""把「主张 → 资料」这一步单独问一次模型（挂来源轮）。

为什么单独一轮：本地 8B 在「写稿 + 列主张 + 引来源」的长提示里几乎不写来源
（实测 28 条主张 0 条挂上），但把主张单独拎出来问，它能答对（实测 4/4）。
所以这里只做一件事：给每条主张找候选 source_id，**不改写主张、不改审核状态**。
挂上来源 ≠ 事实成立：核查状态一律保持「待核实」，由人逐条确认。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from core.enums import ClaimKind
from core.llm_io import ClaimOut, ClaimSourceMapOut

MODULE = "claim_sources"


@dataclass(frozen=True, slots=True)
class AttachSummary:
    """claims 是替换后的新列表（ClaimOut 是 frozen，只能整条替换）。"""

    claims_seen: int
    claims_attached: int
    attempts: int
    claims: tuple[ClaimOut, ...] = ()
    # 模型引用了不存在的资料编号：这些 id 不能进库（外键），但要报出来，
    # 不能像以前那样静默丢掉（审计 F-08）。
    skipped_ids: tuple[str, ...] = ()


def claims_block(claims: Sequence[ClaimOut]) -> str:
    """按 1 起编号列出主张——模型回答时只给编号，避免它改写字句。"""
    lines = []
    for index, claim in enumerate(claims, start=1):
        lines.append(f"{index}. {claim.text}")
    return "\n".join(lines) if lines else "（没有主张）"


def fill_candidate_ids(
    *,
    project,
    sources,
    claims: Sequence[ClaimOut],
    llm,
) -> AttachSummary:
    """给每条主张补候选 source_id；返回替换后的主张列表（原对象不动）。"""
    known = {source.source_id for source in sources}
    original = tuple(claims)
    if not known or not original:
        return AttachSummary(
            claims_seen=len(original), claims_attached=0, attempts=0, claims=original
        )

    from core.ids import utcnow  # 局部导入，避免启动期的循环依赖

    result = llm.generate_json(
        MODULE,
        out_model=ClaimSourceMapOut,
        project=project,
        sources=sources,
        idempotency_key=f"claim_sources:{project.id}:{utcnow().isoformat()}",
        extra={"claims_block": claims_block(original)},
    )
    attached = 0
    updated: list[ClaimOut] = []
    skipped: list[str] = []
    mapped = {mapping.claim_seq: mapping for mapping in result.data.mappings}
    for index, claim in enumerate(original, start=1):
        mapping = mapped.get(index)
        if mapping is None or claim.claim_kind is ClaimKind.missing_info:
            updated.append(claim)
            continue
        valid: list[str] = []
        for sid in mapping.source_ids:
            if sid not in known:
                if sid not in skipped:
                    skipped.append(sid)
                continue
            if sid not in valid:
                valid.append(sid)
        if not valid:
            updated.append(claim)
            continue
        # ClaimOut 的候选来源最多 6 条，model_copy 不跑校验，这里手动截断。
        updated.append(claim.model_copy(update={"candidate_source_ids": valid[:6]}))
        attached += 1
    return AttachSummary(
        claims_seen=len(original),
        claims_attached=attached,
        attempts=len(result.attempts),
        claims=tuple(updated),
        skipped_ids=tuple(skipped),
    )
