"""策略生成（01 §6）：项目 + 资料 → 一版可编辑的策略草稿。

这里只做编排：取输入、调模型、落 prompt_run、写策略、写 generated 事件。
真正的"事实校验"发生在内容阶段（策略里没有逐条主张，只有命題级假设）。
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from core.enums import ActorType, EventAction, LlmErrorClass, TargetType
from core.ids import new_id, utcnow
from core.llm_io import StrategyOut
from core.schemas import PromptRun, ReviewEvent, StrategyDraft
from core.workflow import strategy_draft_from_out
from services import prompt_runs
from services.errors import ServiceError
from services.llm_client import LLMClient, LlmError, LlmResult


# ServiceError 由 services.errors 提供，这里再导出一次，既有 import 路径继续可用。


@dataclass(frozen=True, slots=True)
class StrategyRun:
    strategy: StrategyDraft
    llm: LlmResult
    prompt_runs: tuple[PromptRun, ...]


def preflight(project, sources) -> None:
    """硬前置条件只有两条：项目存在、至少一条资料。

    背景/目标为空时生成结果会空泛，但那属于质量建议：UI 用提示条说明，
    不在服务层直接拒绝——否则用户第一次点"生成"就被挡住。
    """
    if project is None:
        raise ServiceError("项目不存在，可能已被删除；请回首页重新选择项目")
    if not sources:
        raise ServiceError(
            "这个项目还没有任何资料。请先在「① 项目与资料」里添加至少一条资料，"
            "否则生成的内容会缺少事实依据"
        )


def generate_strategy(
    project_id: str,
    *,
    repo,
    llm: LLMClient,
    force_new_version: bool = True,
    source_ids: list[str] | None = None,
) -> StrategyRun:
    """生成一版策略。

    `source_ids` 为空表示用全部资料；给了就只喂这几条——模型看不到的资料，
    它也不可能引用，这是"这次只用新拿到的那几条"的实现方式。
    """
    project = repo.get_project(project_id)
    sources = repo.list_sources(project_id)
    if source_ids:
        wanted = [str(sid) for sid in source_ids]
        allowed = set(wanted)
        known = {item.source_id for item in sources}
        missing = [sid for sid in wanted if sid not in known]
        if missing:
            raise ServiceError(
                "这几条资料已经不在了：" + "、".join(missing) + "。刷新页面重新选择。"
            )
        sources = [item for item in sources if item.source_id in allowed]
    preflight(project, sources)

    latest = repo.latest_strategy(project_id)
    version = repo.next_strategy_version(project_id) if force_new_version or latest is None else latest.version
    idempotency_key = f"strategy:{project_id}:v{version}:{uuid4().hex[:12]}"

    try:
        result = llm.generate_json(
            "strategy",
            out_model=StrategyOut,
            project=project,
            sources=sources,
            idempotency_key=idempotency_key,
        )
    except LlmError as exc:
        _persist_failure(repo, project_id, exc)
        raise ServiceError(exc.message_zh, error_class=exc.error_class, detail=exc.detail) from exc

    runs = prompt_runs.persist(
        repo,
        prompt_runs.build_prompt_runs(project_id=project_id, meta=result.meta, attempts=result.attempts),
    )
    assert isinstance(result.data, StrategyOut)
    draft = strategy_draft_from_out(project_id, version, result.data, prompt_run_id=runs[-1].id)
    # add_strategy 会在版本号被抢时自动顺延（F-04），事件与返回值都按实际落库那一版写。
    persisted = repo.add_strategy(draft)
    repo.add_event(
        ReviewEvent(
            id=new_id("review"),
            project_id=project_id,
            target_type=TargetType.strategy,
            target_id=persisted.id,
            target_version=persisted.version,
            action=EventAction.generated,
            actor_type=ActorType.ai,
            note=f"{result.module} {result.prompt_version} · {len(result.attempts)} 次尝试",
            created_at=utcnow(),
        )
    )
    return StrategyRun(strategy=persisted, llm=result, prompt_runs=runs)


def _persist_failure(repo, project_id: str, exc: LlmError) -> None:
    """失败也留痕：先把已经发生的尝试写进去，再抛给 UI。"""
    if exc.meta is None or not exc.attempts:
        return
    runs = prompt_runs.build_prompt_runs(project_id=project_id, meta=exc.meta, attempts=exc.attempts)
    prompt_runs.persist(repo, runs)
