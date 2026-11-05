"""生成流水线（01 §6）：把"模型输出"变成"可入库的一张内容草稿"。

流水线里没有任何 IO：不调模型、不写库、不读配置。
这样它才能在测试里被反复、确定地跑，也也能被将来的"重判"功能复用。
"""

from __future__ import annotations

from dataclasses import dataclass

from core.enums import ContentType, ProjectType
from core.ids import new_id, utcnow
from core.llm_io import SHOT_SIZES, ContentOut, StrategyOut
from core.schemas import (
    AudienceInsight,
    ChannelPlanItem,
    Claim,
    ClaimSource,
    ContentDraft,
    ExecutionStep,
    KeyMessage,
    ContentPillar,
    Project,
    SourceDocument,
    StrategyDraft,
    ValidationIssue,
)
from core.validation import run_validation


import re

_TC_RE = re.compile(r"^\d{2}:\d{2}-\d{2}:\d{2}$")
# 口播的"18 字"在预设里指的是**单句**，不是整段。我们之前按整段长度判，
# 于是一句话里带三个短句（如"先别急着下单，包带长度很多人都挑错了"共 20 字）也被判失败——
# 真实模型十次里失败九次就是这么来的。现在按句拆开量，硬线放到 20 字并在文案里点名是哪一句。
_VO_SENTENCE_SPLIT = re.compile(r"[。！？；;!?，,、]+")
_VO_SENTENCE_MAX = 20
# 界面跟流水线共用同一把尺子（F-26）：原来编辑页按整段 18 字判，允许存下的稿子
# 反而会被流水线判超长。
VO_SENTENCE_MAX = _VO_SENTENCE_MAX
_VO_TOTAL_MAX = 60
# 口播稿正文的最小字数：8 段 × 30 字的合规下限是 240，门槛设 200 才不会把合规输出打回。
VIDEO_COPY_MIN_CHARS = 200


class PipelineError(RuntimeError):
    """流水线无法继续（例如内容形状与内容类型不匹配）；消息可直接展示。"""


def vo_sentence_errors(vo: str) -> list[str]:
    """返回口播里超长的句子（按标点切句，口径与 `_check_content_shape` 一致）。"""
    return [
        sentence.strip()
        for sentence in _VO_SENTENCE_SPLIT.split(vo or "")
        if len(sentence.strip()) > _VO_SENTENCE_MAX
    ]


@dataclass(frozen=True, slots=True)
class PipelineStats:
    fact_claims: int
    with_valid_source: int
    without_source: int
    pending: int
    duplicates_merged: int


@dataclass(frozen=True, slots=True)
class PipelineResult:
    content: ContentDraft
    claims: tuple[Claim, ...]
    links: tuple[ClaimSource, ...]
    issues: tuple[ValidationIssue, ...]
    stats: PipelineStats


def strategy_draft_from_out(
    project_id: str,
    version: int,
    out: StrategyOut,
    *,
    prompt_run_id: str | None = None,
) -> StrategyDraft:
    return StrategyDraft(
        id=new_id("strategy"),
        project_id=project_id,
        version=version,
        objective=out.objective,
        audience_insights=[
            AudienceInsight(text=item.text, is_assumption=item.is_assumption)
            for item in out.audience_insights
        ],
        key_messages=[KeyMessage(text=item.text, priority=item.priority) for item in out.key_messages],
        content_pillars=[ContentPillar(name=item.name, angle=item.angle) for item in out.content_pillars],
        channel_plan=[
            ChannelPlanItem(platform=item.platform, cadence=item.cadence, note=item.note)
            for item in out.channel_plan
        ],
        execution_checklist=[
            ExecutionStep(step=item.step, owner=item.owner, due_hint=item.due_hint)
            for item in out.execution_checklist
        ],
        missing_information=list(out.missing_information),
        prompt_run_id=prompt_run_id,
        created_at=utcnow(),
    )


def _check_content_shape(out: ContentOut, content_type: ContentType, *, strict: bool = False) -> None:
    sections = out.structured_sections or {}
    body = (out.body or "").strip()
    if content_type is ContentType.short_video_script:
        shots = sections.get("shots")
        if not isinstance(shots, list) or not shots:
            raise PipelineError("短视频脚本必须有分镜（structured_sections.shots），模型这次没给出来")
        if strict:
            # 实测教训：模型会用一句"这条视频讲清了四件事"糊过去，分镜与正文都是空的。
            if len(shots) < 6:
                raise PipelineError(
                    f"短视频脚本只给了 {len(shots)} 个分镜，至少要 6 个（60 秒竖屏通常 8–12 个），请重写"
                )
            for index, shot in enumerate(shots, start=1):
                if not isinstance(shot, dict):
                    raise PipelineError(f"第 {index} 个分镜不是对象，请按字段表重写")
                timecode = str(shot.get("timecode", "")).strip()
                if not _TC_RE.match(timecode):
                    raise PipelineError(
                        f"第 {index} 个分镜的时间码「{timecode}」不合规，必须写成 00:00-00:03 这种格式"
                    )
                shot_size = str(shot.get("shot_size", "")).strip()
                if shot_size not in SHOT_SIZES:
                    raise PipelineError(
                        f"第 {index} 个分镜的景别「{shot_size}」不合规，只能取 {'/'.join(SHOT_SIZES)} 之一"
                    )
                audio = str(shot.get("audio", "")).strip()
                if not audio:
                    raise PipelineError(f"第 {index} 个分镜缺少音效 / BGM（audio），要写到具体类型")
                vo = str(shot.get("vo", "")).strip()
                if len(vo) > _VO_TOTAL_MAX:
                    raise PipelineError(
                        f"第 {index} 个分镜的口播整段有 {len(vo)} 字，太长了："
                        f"一镜最多两句、合计 {_VO_TOTAL_MAX} 字内，请压短"
                    )
                sentences = [s for s in _VO_SENTENCE_SPLIT.split(vo) if s.strip()]
                for sentence in sentences:
                    if len(sentence) > _VO_SENTENCE_MAX:
                        raise PipelineError(
                            f"第 {index} 个分镜有一句口播「{sentence[:30]}」共 {len(sentence)} 字，"
                            f"超过单句 {_VO_SENTENCE_MAX} 字的上限，请在这一句里加标点拆成两句"
                        )
            if len(body) < 300:
                raise PipelineError(f"短视频脚本正文只有 {len(body)} 字，至少要 300 字的完整脚本，请重写")
    elif content_type is ContentType.social_post:
        hashtags = sections.get("hashtags")
        if not isinstance(hashtags, list):
            raise PipelineError("社交文案必须给出话题标签（structured_sections.hashtags）")
        if strict and len(body) < 80:
            raise PipelineError(f"社交文案正文只有 {len(body)} 字，至少要有 80 字的具体信息，请重写")
    elif content_type is ContentType.video_copy:
        segments = sections.get("segments")
        if not isinstance(segments, list) or not segments:
            raise PipelineError("视频文案必须有分段（structured_sections.segments），模型这次没给出来")
        if strict:
            if len(segments) < 4:
                raise PipelineError(
                    f"口播文案只有 {len(segments)} 段，至少 4 段且要与脚本分镜一一对应，请重写"
                )
            for segment in segments:
                speech = str(segment.get("speech", "")).strip() if isinstance(segment, dict) else ""
                if len(speech) < 20:
                    raise PipelineError("口播文案有段落不足 20 字，等于没内容，每段请写到 30–70 字")
            # 实测校准：8 段 × 30 字 = 240 字，若门槛设 250，合规输出也会被打回；
            # 所以门槛取 200（给"段数少但每段足量"留余量），并在文案里写清差多少。
            if len(body) < VIDEO_COPY_MIN_CHARS:
                short_by = VIDEO_COPY_MIN_CHARS - len(body)
                raise PipelineError(
                    f"口播文案正文只有 {len(body)} 字，至少要 {VIDEO_COPY_MIN_CHARS} 字"
                    f"（还差 {short_by} 字）：请把每段补到 30–70 字，逐段给具体信息，不要只写一句概括"
                )


def content_draft_from_out(
    project_id: str,
    version: int,
    content_type: ContentType,
    out: ContentOut,
    *,
    strategy_id: str | None = None,
    prompt_run_id: str | None = None,
    strict: bool = False,
) -> ContentDraft:
    if content_type is ContentType.short_video_script:
        out = soften_long_vo(out)
    _check_content_shape(out, content_type, strict=strict)
    return ContentDraft(
        id=new_id("content"),
        project_id=project_id,
        version=version,
        content_type=content_type,
        title=out.title,
        body=out.body,
        structured_sections=dict(out.structured_sections),
        strategy_id=strategy_id,
        prompt_run_id=prompt_run_id,
        created_at=utcnow(),
    )


def run_content_pipeline(
    project: Project,
    sources: list[SourceDocument] | tuple[SourceDocument, ...],
    out: ContentOut,
    *,
    content_type: ContentType,
    version: int,
    strategy_id: str | None = None,
    prompt_run_id: str | None = None,
    strict: bool = False,
) -> PipelineResult:
    """步骤 0–6 中不涉及 IO 的部分：内容形状 → 主张抽取 → 来源校验 → 去重 → 状态裁决。

    `strict=True` 时额外检查"够不够详尽"（分镜/段落数量与正文字数）。真实生成走 strict，
    这样一句"这条视频讲清了四件事"不会再被当成合格脚本存进库。
    """
    draft = content_draft_from_out(
        project.id,
        version,
        content_type,
        out,
        strategy_id=strategy_id,
        prompt_run_id=prompt_run_id,
        strict=strict,
    )
    known_source_ids = {source.source_id for source in sources}
    validation = run_validation(project.id, draft.id, out.claims, known_source_ids)
    stats = PipelineStats(**validation.stats)
    return PipelineResult(
        content=draft,
        claims=validation.claims,
        links=validation.links,
        issues=validation.issues,
        stats=stats,
    )


def script_block_of(draft) -> str:
    """把一版脚本的分镜压成"给模型看"的文本块（口播稿要逐镜对应，不能凭空写）。"""
    shots = (draft.structured_sections or {}).get("shots") or []
    lines: list[str] = []
    for index, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            continue
        no = shot.get("no", index)
        parts = [
            f"镜{no}",
            f"[{shot.get('timecode', '') or '—'}]",
            f"{shot.get('shot_size', '') or '—'}",
            f"画面：{shot.get('visual', '')}",
        ]
        if shot.get("vo"):
            parts.append(f"口播：{shot['vo']}")
        if shot.get("audio"):
            parts.append(f"音效：{shot['audio']}")
        parts.append(f"时长：{shot.get('duration_s', '')}s")
        lines.append(" | ".join(str(part) for part in parts))
    return "\n".join(lines) if lines else "（这一版脚本没有分镜）"


def _split_long_sentences(vo: str) -> str:
    """把超长句在标点处拆开；没有标点就按字数硬切并补一个逗号。

    目的不是"改内容"，而是把模型写成一句话的长台词变成两句——这正是预设里
    "口播单句 ≤18 字"想要的效果，也避免了为了一个标点问题整篇重写。
    """
    text = vo.strip()
    if not text:
        return text
    pieces: list[str] = []
    for sentence in _VO_SENTENCE_SPLIT.split(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        while len(sentence) > _VO_SENTENCE_MAX:
            # 优先在半句的停顿词后断开，读起来更像人话
            cut = max(
                sentence.rfind("的", 0, _VO_SENTENCE_MAX),
                sentence.rfind("了", 0, _VO_SENTENCE_MAX),
                sentence.rfind("就", 0, _VO_SENTENCE_MAX),
                sentence.rfind("再", 0, _VO_SENTENCE_MAX),
            )
            if cut < _VO_SENTENCE_MAX // 2:
                cut = _VO_SENTENCE_MAX - 1
            pieces.append(sentence[: cut + 1])
            sentence = sentence[cut + 1 :].lstrip("，,、 ")
        if sentence:
            pieces.append(sentence)
    return "，".join(pieces)


def soften_long_vo(out: ContentOut) -> ContentOut:
    """返回一份"口播已按句拆好"的副本（内容不变，只加停顿）。

    真实模型经常写「先别急着下单，包带长度很多人都挑错了，三十秒说清四件事。」
    这类整段 25 字、但每句都合规的台词。以前整段判长度 → 判定失败 → 让模型"拆短"
    → 它本来就写的是短句 → 越改越短仍不达标。现在在入库前先按句归一化，
    只有真的删改不动的才继续要求模型重写。
    """
    shots = (out.structured_sections or {}).get("shots")
    if not isinstance(shots, list) or not shots:
        return out
    changed = False
    new_shots: list[dict[str, object]] = []
    for shot in shots:
        if not isinstance(shot, dict):
            new_shots.append(shot)  # type: ignore[arg-type]
            continue
        vo = str(shot.get("vo", ""))
        softened = _split_long_sentences(vo)
        if softened != vo:
            changed = True
            shot = {**shot, "vo": softened}
        new_shots.append(shot)
    if not changed:
        return out
    sections = dict(out.structured_sections or {})
    sections["shots"] = new_shots
    return out.model_copy(update={"structured_sections": sections})


def _shot_no_of(segment: dict, index: int) -> int:
    """把一段口播的 `shot_no` 安全转成整数，失败时给可读的中文错误。

    旧写法 `int(segment.get("shot_no", 0))` 在模型漏写/写 null 时抛 TypeError：
    它不是 ValueError，会绕过 llm_client 的修复重试直接冒到 UI（F-09），
    而且 prompt_run 里连失败记录都不会留。这里统一抛 PipelineError，
    由 `check_content_detail` 转成 ValueError，作为"可修复的模型错误"重问。
    """
    raw = segment.get("shot_no")
    if raw is None:
        raise PipelineError(
            f"第 {index} 段口播缺少 shot_no：必须写清这段对应脚本的第几个分镜（如 3），请补上"
        )
    if isinstance(raw, bool):
        raise PipelineError(
            f"第 {index} 段口播的 shot_no 写成了布尔值，请写分镜序号（如 3）"
        )
    if isinstance(raw, float) and not raw.is_integer():
        raise PipelineError(
            f"第 {index} 段口播的 shot_no「{raw}」不是整数，请写分镜序号（如 3）"
        )
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise PipelineError(
            f"第 {index} 段口播的 shot_no「{raw}」不是整数，请写分镜序号（如 3）"
        ) from None


def check_content_detail(
    out: ContentOut,
    content_type: ContentType,
    *,
    expected_shots: int | None = None,
    require_claims: bool = False,
) -> None:
    """交付门槛：内容够不够详尽。抛 ValueError 供 LLM 客户端当失败重问。

    单独暴露成公开函数，是因为它有两个调用点：服务层的生成入口（strict 流程）
    与 LLM 客户端的修复重试（模型给了合规但空洞的输出时，要带着原因再问一次）。

    `expected_shots` 只在"按脚本生成口播稿"时传入：口播稿必须与分镜一一对应，
    段数不等于镜数就是没按脚本写，直接判不合格。
    """
    if content_type is ContentType.short_video_script:
        # 先按句拆好再判：能自动拆的就不该让模型重写（用户实测失败率高的主因）
        out = soften_long_vo(out)
    if require_claims and not out.claims:
        raise ValueError(
            "一条 claim 都没有：正文里出现的事实必须逐条列进 claims（至少 3 条），"
            "否则导出会显示「0 条待核实」，等于把风险藏起来，请补上"
        )
    try:
        _check_content_shape(out, content_type, strict=True)
        if content_type is ContentType.video_copy and expected_shots:
            segments = out.structured_sections.get("segments") or []
            if len(segments) != expected_shots:
                raise PipelineError(
                    f"口播稿给了 {len(segments)} 段，但脚本有 {expected_shots} 个分镜："
                    "必须一个分镜对应一段，请按分镜重写"
                )
            shot_nos = {
                # 逐段安全取镜号：None / 非数字给出可读错误，而不是 TypeError（F-09）
                _shot_no_of(segment, index)
                for index, segment in enumerate(segments, start=1)
                if isinstance(segment, dict)
            }
            missing = [n for n in range(1, expected_shots + 1) if n not in shot_nos]
            if missing:
                raise PipelineError(
                    "口播稿有分镜没写到：" + "、".join(f"镜{n}" for n in missing) + "，请补上"
                )
    except PipelineError as exc:
        raise ValueError(str(exc)) from exc


def scenario_of(project: Project) -> ProjectType:
    return project.project_type
