"""内容生成（01 §6）：项目 + 资料（+ 策略）→ 一版带事实标注的内容草稿。

区别于点"生成一篇文案"的地方：这里生成完立刻做来源校验与状态裁决，
所以落库的草稿天生带得住"哪句有来源、哪句待核实"。
"""

from __future__ import annotations

import logging

from dataclasses import dataclass
from uuid import uuid4

from core.enums import (
    ActorType,
    ContentType,
    EventAction,
    IssueCode,
    LlmErrorClass,
    TargetType,
)
from core.ids import new_id, utcnow
from core.llm_io import ContentGenOut, ContentOut
from core.schemas import Claim, ClaimSource, ContentDraft, PromptRun, ReviewEvent, ValidationIssue
from core.workflow import (
    PipelineStats,
    check_content_detail,
    run_content_pipeline,
    script_block_of,
)
from services import prompt_runs
from services import claim_source_service
from services.llm_client import LLMClient, LlmError, LlmResult
from services.strategy_service import ServiceError, preflight

log = logging.getLogger(__name__)

MODULE_BY_TYPE: dict[ContentType, str] = {
    ContentType.short_video_script: "video_script",
    ContentType.social_post: "social_post",
    ContentType.video_copy: "video_copy",
}


@dataclass(frozen=True, slots=True)
class ContentRun:
    content: ContentDraft
    claims: tuple[Claim, ...]
    links: tuple[ClaimSource, ...]
    issues: tuple[ValidationIssue, ...]
    stats: PipelineStats
    llm: LlmResult
    prompt_runs: tuple[PromptRun, ...]


def generate_content(
    project_id: str,
    content_type: ContentType,
    *,
    repo,
    llm: LLMClient,
    strategy_id: str | None = None,
    script_id: str | None = None,
    source_ids: list[str] | None = None,
    user_note: str = "",
) -> ContentRun:
    project = repo.get_project(project_id)
    all_sources = repo.list_sources(project_id)
    preflight(project, all_sources)

    # 让人能挑"这一篇参考哪几条资料"：没选的资料模型根本看不到。
    # 这比"先全给、事后过滤主张"可靠——模型不会引用它没看到的东西。
    sources = all_sources
    if source_ids is not None:
        wanted = [sid for sid in source_ids if sid]
        known = {item.source_id for item in all_sources}
        missing = [sid for sid in wanted if sid not in known]
        if missing:
            raise ServiceError(
                "这几条资料已经不在了：" + "、".join(missing) + "。刷新页面重新选择。"
            )
        if not wanted:
            raise ServiceError("至少要选一条资料，否则内容没有可依据的事实。")
        selected = set(wanted)
        sources = [item for item in all_sources if item.source_id in selected]

    strategy = repo.get_strategy(strategy_id) if strategy_id else repo.latest_strategy(project_id)

    # 口播稿是"脚本的下游产物"：没有脚本就没有可念的内容，
    # 所以这里强制要求一版脚本，并把它的分镜原文喂给模型（不给分镜，段数/镜号/信息点全对不上）。
    script = None
    script_block = ""
    expected_shots: int | None = None
    if content_type is ContentType.video_copy:
        script = repo.get_content(script_id) if script_id else repo.latest_content(
            project_id, ContentType.short_video_script
        )
        if script is None:
            raise ServiceError(
                "还没有短视频脚本：先在「③ 内容编辑与审核 → 短视频脚本」生成一版脚本，"
                "再按那一版的分镜生成口播文案。"
            )
        script_block = script_block_of(script)
        expected_shots = len((script.structured_sections or {}).get("shots") or [])

    version = repo.next_content_version(project_id, content_type)
    # 关键：版本号只在成功落库后才前进，所以"同版本号"会重复出现。
    # 若 key 里只有版本号，第二次失败重试就会撞上 prompt_run 的
    # UNIQUE(idempotency_key, attempt) —— 用户点两次「再生成一版」时正好踩中。
    # 因此每次调用带一个运行期随机后缀：同一次生成内部重试仍共享 key（这是它存在的意义），
    # 两次独立生成不会相撞。
    idempotency_key = f"content:{project_id}:{content_type.value}:v{version}:{uuid4().hex[:12]}"

    try:
        result = llm.generate_json(
            MODULE_BY_TYPE[content_type],
            out_model=ContentGenOut,
            project=project,
            sources=sources,
            idempotency_key=idempotency_key,
            # "字段合规但内容空洞"要走修复重试：模型只写一句"这条视频讲清了…"时，
            # 让它带着"太短/分镜太少"的原因重写一次，而不是把空洞稿存进库。
            check=lambda data: check_content_detail(
                data,
                content_type,
                expected_shots=expected_shots,
                # 生成出来的稿子必须自带 claim：0 条 claim 的稿子导出去是「0 条待核实」，
                # 等于把"没人核对过"这件事藏起来，这里直接判失败让它重写。
                require_claims=True,
            ),
            strategy=strategy,
            content_type=content_type,
            platform=(strategy.channel_plan[0].platform if strategy and strategy.channel_plan else ""),
            user_note=user_note,
            extra=(
                {"script_block": script_block, "shot_count": str(expected_shots or 0)}
                if content_type is ContentType.video_copy
                else None
            ),
        )
    except LlmError as exc:
        _persist_failure(repo, project_id, exc)
        raise ServiceError(exc.message_zh, error_class=exc.error_class, detail=exc.detail) from exc

    runs = prompt_runs.persist(
        repo,
        prompt_runs.build_prompt_runs(project_id=project_id, meta=result.meta, attempts=result.attempts),
    )
    assert isinstance(result.data, ContentOut)
    out: ContentOut = result.data
    # 本地模型常在长提示里不写来源：单独问一轮「你这条主张是哪份资料支持的」。
    # 只填候选，不改审核状态；挂不上就照旧待核实。
    attach_skipped: tuple[str, ...] = ()
    attach_error: str = ""
    if getattr(llm, "settings", None) is not None and llm.settings.attach_sources:
        try:
            attach = claim_source_service.fill_candidate_ids(
                project=project,
                sources=sources,
                claims=result.data.claims,
                llm=llm,
            )
            attach_skipped = attach.skipped_ids
            log.info(
                "claim_sources attached=%s seen=%s attempts=%s skipped=%s",
                attach.claims_attached,
                attach.claims_seen,
                attach.attempts,
                list(attach_skipped),
            )
            out = out.model_copy(update={"claims": list(attach.claims)})
        except Exception as exc:  # 挂来源失败不该让整条内容生成失败
            # 但也不能只进日志（审计 F-27）：用户看到的是"每条都待核实"，
            # 却不知道是"模型没找到来源"还是"这一步没跑成"。记下来，随校验问题一起展示。
            attach_error = f"{type(exc).__name__}: {exc}"
            log.warning("claim_sources failed: %s", exc)
    pipeline = run_content_pipeline(
        project,
        sources,
        out,
        content_type=content_type,
        version=version,
        strategy_id=strategy.id if strategy else None,
        prompt_run_id=runs[-1].id,
        strict=True,
    )
    # 用返回值而不是 pipeline.content：版本号撞车时仓库会整包重插并换版本号，
    # 事件与返回值必须写实际落库的那一版，否则审计记录永远指向不存在的版本。
    issues = tuple(pipeline.issues)
    if attach_skipped:
        # 模型挂来源时引用了不存在的编号：不能进库（外键），但要在校验结果里留痕，
        # 否则用户只看到"没挂上"，不知道模型编了个编号（审计 F-08）。
        issue = ValidationIssue(
            id=new_id("issue"),
            project_id=project_id,
            content_id=pipeline.content.id,
            code=IssueCode.source_id_not_found,
            detail=(
                "挂来源轮引用了不存在的资料编号："
                + "、".join(attach_skipped)
                + "（已忽略，这些主张仍是待核实）"
            ),
            created_at=utcnow(),
        )
        issues = (*issues, issue)
    if attach_error:
        # 挂来源这一轮整体失败（超时、模型返回垃圾、网络断）：不进日志就算了，
        # 让用户在看校验问题时知道"这一步没跑成"（审计 F-27）。
        issue = ValidationIssue(
            id=new_id("issue"),
            project_id=project_id,
            content_id=pipeline.content.id,
            code=IssueCode.claim_without_source,
            detail=(
                "挂来源这一步没跑成（"
                + attach_error[:200]
                + "）：这些主张暂时没有候选来源，仍是「待核实」；补资料或重新生成可以再试"
            ),
            created_at=utcnow(),
        )
        issues = (*issues, issue)
    persisted = repo.add_content_bundle(
        pipeline.content, pipeline.claims, pipeline.links, issues
    )
    repo.add_event(
        ReviewEvent(
            id=new_id("review"),
            project_id=project_id,
            target_type=TargetType.content,
            target_id=persisted.id,
            target_version=persisted.version,
            action=EventAction.generated,
            actor_type=ActorType.ai,
            note=(
                f"{result.module} {result.prompt_version} · {len(result.attempts)} 次尝试 · "
                f"资料 {len(sources)} 条 · 待核实 {pipeline.stats.pending} 条"
                + (" · 含作者自述要求" if user_note.strip() else "")
            ),
            created_at=utcnow(),
        )
    )
    return ContentRun(
        content=persisted,
        claims=pipeline.claims,
        links=pipeline.links,
        issues=issues,
        stats=pipeline.stats,
        llm=result,
        prompt_runs=runs,
    )


def _persist_failure(repo, project_id: str, exc: LlmError) -> None:
    if exc.meta is None or not exc.attempts:
        return
    prompt_runs.persist(
        repo, prompt_runs.build_prompt_runs(project_id=project_id, meta=exc.meta, attempts=exc.attempts)
    )
