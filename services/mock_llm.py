"""离线模式下的"假模型"：不用网络也能走通完整流程。

为什么不直接把示例 JSON 写死成夹具：
- 写死的话，换个项目（用户自己填的表）演示就崩；
- 用规则从输入推导，任何项目都能跑出结构合法、内容与资料对得上的草稿，
  演示才敢用"现场新建项目"这条路。
代价是它不会写出好文案——它只是**让流程先跑通**，文案质量靠 live 模型与人工。
"""

from __future__ import annotations

from core.enums import ClaimKind, ContentType, ProjectType
from core.llm_io import (
    AudienceInsightOut,
    ChannelPlanOut,
    ClaimOut,
    ContentOut,
    ContentPillarOut,
    ExecutionStepOut,
    KeyMessageOut,
    QueryPlanOut,
    ResearchBriefOut,
    ShotOut,
    StrategyOut,
)
from core.schemas import Project, SourceDocument, StrategyDraft

SCENARIO_NAMES: dict[ProjectType, str] = {
    ProjectType.intangible_heritage: "非遗",
    ProjectType.local_tourism: "文旅",
    ProjectType.cultural_product: "文创",
    ProjectType.other: "传播",
}

PILLARS: dict[ProjectType, tuple[tuple[str, str], ...]] = {
    ProjectType.intangible_heritage: (
        ("工序细节", "把「要经过哪些道工序、每道大概多久」讲清楚"),
        ("手作现场", "用可拍摄的现场动作代替形容词"),
        ("一次体验", "给出低门槛的参与方式，而不是只让人仰望"),
    ),
    ProjectType.local_tourism: (
        ("行程可执行", "半天/一晚各能做什么，按时间排开"),
        ("关键信息卡", "开放时间、票价、预约方式逐条列清"),
        ("避坑提示", "把容易踩空的环节提前说明"),
    ),
    ProjectType.cultural_product: (
        ("参数说清", "尺寸、材质、容量、洗涤方式直接给数字"),
        ("纹样来历", "说清图案取自什么、做了什么改动"),
        ("不越界的背书", "明确「非联名、非传承人作品」"),
    ),
    ProjectType.other: (
        ("事实优先", "先给可核对的信息，再谈感受"),
        ("场景化", "让人知道什么时候会用到"),
        ("可核对", "每个数字都能对应到资料"),
    ),
}

CHECKLIST: tuple[tuple[str, str, str], ...] = (
    ("把资料逐条登记为 source_id 并核对标题", "内容", "第 1 周"),
    ("按平台确定发布节奏与素材清单", "运营", "第 1 周"),
    ("产出首条内容并标注引用来源", "内容", "第 1 周"),
    ("人工逐条确认事实性主张", "负责人", "第 2 周"),
    ("按反馈改一版并留档", "内容", "第 2 周"),
)


def _first_sentence(text: str, limit: int = 120) -> str:
    cleaned = " ".join(text.split())
    for mark in "。！？!?":
        index = cleaned.find(mark)
        if 0 < index < limit:
            return cleaned[: index + 1]
    return cleaned[:limit] + ("…" if len(cleaned) > limit else "")


def _split(text: str, separators: str = "；;、，,") -> list[str]:
    import re

    return [part.strip() for part in re.split(f"[{re.escape(separators)}]", text) if part.strip()]


def _flags(sources: list[SourceDocument] | tuple[SourceDocument, ...]) -> list[SourceDocument]:
    seen: set[str] = set()
    ordered: list[SourceDocument] = []
    for source in sources:
        key = source.source_id.casefold()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(source)
    return ordered


def missing_information(sources: list[SourceDocument] | tuple[SourceDocument, ...]) -> list[str]:
    items: list[str] = []
    if any(source.is_demo_data for source in sources):
        items.append("当前资料为演示用虚构内容，对外发布前必须替换为真实资料并重新核对")
    if not any(("公告" in source.title) or ("官方" in source.title) for source in sources):
        items.append("缺少可引用的官方公告（开放时间、票价、预约方式等易变信息）")
    if not any(source.source_type == "user_provided" for source in sources):
        items.append("缺少项目方提供的一手资料")
    return items or ["资料已覆盖主要信息，仍建议补充一条近 30 天内的官方口径"]


def strategy_out(
    project: Project, sources: list[SourceDocument] | tuple[SourceDocument, ...]
) -> StrategyOut:
    unique = _flags(sources)
    insights = [
        AudienceInsightOut(text=item[:200], is_assumption=True)
        for item in _split(project.audiences)[:4]
    ] or [AudienceInsightOut(text="目标受众尚未细化，先按泛人群假设", is_assumption=True)]

    messages = [
        KeyMessageOut(text=_first_sentence(source.content), priority=index)
        for index, source in enumerate(unique[:4], start=1)
    ] or [KeyMessageOut(text="先用资料把「是什么、怎么做」讲清楚", priority=1)]

    pillars = [
        ContentPillarOut(name=name, angle=angle) for name, angle in PILLARS[project.project_type]
    ]
    channels = [
        ChannelPlanOut(platform=platform, cadence="每周 2 条", note="首条先讲清楚一个具体事实")
        for platform in (_split(project.platforms)[:4] or ["待定平台"])
    ]
    steps = [ExecutionStepOut(step=step, owner=owner, due_hint=due) for step, owner, due in CHECKLIST]

    return StrategyOut(
        objective=(project.goals or "让目标受众知道一件具体的事").strip()[:400],
        audience_insights=insights,
        key_messages=messages,
        content_pillars=pillars,
        channel_plan=channels,
        execution_checklist=steps,
        missing_information=missing_information(unique),
    )


def _claims(unique: list[SourceDocument]) -> list[ClaimOut]:
    claims: list[ClaimOut] = []
    for source in unique[:4]:
        claims.append(
            ClaimOut(
                text=_first_sentence(source.content, limit=100),
                evidence_text=source.content[:300],
                candidate_source_ids=[source.source_id],
                claim_kind=ClaimKind.factual,
            )
        )
    if not claims:
        claims.append(
            ClaimOut(
                text="项目资料尚未录入，内容只能作为待补充的提纲",
                claim_kind=ClaimKind.missing_info,
            )
        )
    return claims


def content_out(
    project: Project,
    sources: list[SourceDocument] | tuple[SourceDocument, ...],
    content_type: ContentType,
) -> ContentOut:
    unique = _flags(sources)
    claims = _claims(unique)
    scenario = SCENARIO_NAMES[project.project_type]

    if content_type is ContentType.short_video_script:
        picks = unique[:3] or []
        shots: list[ShotOut] = []
        lines: list[str] = []
        for index, source in enumerate(picks, start=1):
            sentence = _first_sentence(source.content)
            shots.append(
                ShotOut(
                    no=index,
                    duration_s=8.0,
                    visual=f"实景/特写：{source.title[:24]}",
                    vo=sentence,
                    on_screen=f"[{source.source_id}]",
                )
            )
            lines.append(f"{index}. {shots[-1].visual}｜口播：{sentence}")
        if not shots:
            shots.append(
                ShotOut(no=1, duration_s=8.0, visual="项目方提供的素材画面", vo="资料待补充", on_screen="")
            )
            lines.append("1. 项目方提供的素材画面｜口播：资料待补充")
        body = "\n".join(lines) + "\n结尾：提示观众「资料细节以官方发布为准」。"
        return ContentOut(
            title=f"{project.name[:40]}｜60 秒{scenario}脚本",
            body=body[:8000],
            structured_sections={"shots": [shot.model_dump() for shot in shots]},
            claims=claims,
        )

    if content_type is ContentType.video_copy:
        picks = unique[:3] or []
        segments: list[dict[str, object]] = []
        lines: list[str] = []
        for index, source in enumerate(picks, start=1):
            sentence = _first_sentence(source.content, limit=90)
            segments.append(
                {
                    "no": index,
                    "speech": sentence,
                    "duration_s": 8.0,
                    "shot_no": index,
                }
            )
            lines.append(f"第 {index} 段（对应镜号 {index}）：{sentence}")
        if not segments:
            segments.append(
                {"no": 1, "speech": "先把资料补上，这段口播才有东西可念。", "duration_s": 6.0, "shot_no": 1}
            )
            lines.append("第 1 段（对应镜号 1）：先把资料补上，这段口播才有东西可念。")
        body = "\n\n".join(lines) + "\n\n结尾旁白：具体安排请以官方发布为准。"
        return ContentOut(
            title=f"{project.name[:40]}｜{scenario}口播文案",
            body=body[:8000],
            structured_sections={"segments": segments},
            claims=claims,
        )

    paragraphs = [f"【{source.title}】{_first_sentence(source.content)}" for source in unique[:3]]
    if not paragraphs:
        paragraphs = ["【待补资料】这条文案目前只有提纲，需要先录入资料来源。"]
    body = "\n\n".join(paragraphs) + "\n\n以上信息来自项目方整理的资料，具体安排以官方发布为准。"
    hashtags = [f"#{scenario}", f"#{project.name[:10]}".replace(" ", "")]
    return ContentOut(
        title=f"{project.name[:40]}｜{scenario}文案",
        body=body[:8000],
        structured_sections={"hashtags": hashtags},
        claims=claims,
    )


def synthesize(
    module: str,
    *,
    project: Project,
    sources: list[SourceDocument] | tuple[SourceDocument, ...],
    content_type: ContentType | None = None,
    strategy: StrategyDraft | None = None,  # noqa: ARG001 - 签名对齐三种模式
    extra: dict[str, str] | None = None,
) -> StrategyOut | ContentOut | QueryPlanOut | ResearchBriefOut:
    if module == "strategy":
        return strategy_out(project, sources)
    if module in ("video_script", "social_post", "video_copy"):
        target = content_type or ContentType(module)
        return content_out(project, sources, target)
    if module == "research_plan":
        return _research_plan_out(extra or {})
    if module == "research_summary":
        return _research_summary_out(extra or {})
    raise ValueError(f"mock 模式不支持模块 {module}")


def _research_plan_out(extra: dict[str, str]) -> QueryPlanOut:
    """离线演示：把问题拆成两条像样的检索词，让人看到"AI 也会拆词"这一步。"""
    question = (extra.get("question") or "山东 文创").strip()
    head = question[:24]
    return QueryPlanOut(queries=[f"{head} 2026", f"{head} 价格 时间 交通"])


def _research_summary_out(extra: dict[str, str]) -> ResearchBriefOut:
    """离线演示：不编造事实，明确写出"这是固定样例"。"""
    question = (extra.get("question") or "这件事").strip()
    return ResearchBriefOut(
        summary=(
            f"（离线演示）关于「{question}」：演示模式不联网读网页，这里只展示摘要长什么样。"
            "真实模式下，这段会由模型依据抓到的网页正文写成 200-400 字的回答，"
            "并在下方列出它用到的网页编号。"
        ),
        key_points=[
            "演示模式不发起真实检索与抓取，正文为固定样例。",
            "真实模式的每一条关键信息都必须能在引用的网页里找到原句。",
            "正文里没讲清的地方会进入「仍需核实」，不会当成事实写进方案。",
        ],
        caveats=["离线演示：以上不是任何真实网页的内容，不能当作调研结论。"],
        used_ids=[],
    )
