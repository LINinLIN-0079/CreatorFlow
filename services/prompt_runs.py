"""把"这一次调用发生了哪些尝试"落成 prompt_run 行（01 §10 留痕要求）。

成功与失败都要记：失败的那几行才是复盘"模型为什么没出结果"的唯一依据。
"""

from __future__ import annotations

from typing import Sequence

from core.enums import LlmMode
from core.ids import new_id, utcnow
from core.schemas import PromptRun
from services.llm_client import LlmAttempt, LlmRunMeta


def build_prompt_runs(
    *, project_id: str, meta: LlmRunMeta, attempts: Sequence[LlmAttempt]
) -> list[PromptRun]:
    return [
        PromptRun(
            id=new_id("prompt"),
            project_id=project_id,
            stage=meta.stage,
            prompt_module=meta.module,
            prompt_version=meta.prompt_version,
            prompt_sha256=meta.prompt_sha256,
            model_name=meta.model_name,
            llm_mode=LlmMode(meta.mode),
            request_hash=meta.request_hash,
            idempotency_key=meta.idempotency_key,
            attempt=attempt.number,
            status=attempt.status,
            error_class=attempt.error_class.value if attempt.error_class else None,
            latency_ms=attempt.latency_ms,
            response_text=attempt.response_text,
            created_at=utcnow(),
        )
        for attempt in attempts
    ]


def persist(repo, runs: Sequence[PromptRun]) -> tuple[PromptRun, ...]:
    return tuple(repo.add_prompt_run(run) for run in runs)
