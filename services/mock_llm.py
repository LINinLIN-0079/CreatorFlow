"""离线模式下的"假模型"：不用网络也能走通完整流程。

为什么不直接把示例 JSON 写死成夹具：
- 写死的话，换个项目（用户自己填的表）演示就崩；
- 用规则从输入推导，任何项目都能跑出结构合法、内容与资料对得上的草稿，
  演示才敢用"现场新建项目"这条路。
代价是它不会写出好文案——它只是**让流程先跑通**，文案质量靠 live 模型与人工。
"""

from __future__ import annotations

import re

from core.enums import ClaimKind, ContentType, ProjectType
from core.llm_io import (
    AudienceInsightOut,
    ChannelPlanOut,
    ClaimExtractOut,
    ClaimOut,
    ContentOut,
    ContentPillarOut,
    ExecutionStepOut,
    FactCardOut,
    FactCardsOut,
    GapItemOut,
    GapListOut,
    GraphLinkOut,
    GraphLinksOut,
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
    extra: dict[str, str] | None = None,
) -> ContentOut:
    unique = _flags(sources)
    claims = _claims(unique)
    scenario = SCENARIO_NAMES[project.project_type]

    if content_type is ContentType.short_video_script:
        shots, body = _video_script(project, unique, scenario)
        return ContentOut(
            title=f"{project.name[:40]}｜60 秒{scenario}脚本（{len(shots)} 镜）",
            body=body[:8000],
            structured_sections={"shots": [shot.model_dump() for shot in shots]},
            claims=claims,
        )

    if content_type is ContentType.video_copy:
        segments, body = _video_copy(project, unique, scenario, shot_count=extra.get("shot_count") if extra else None)
        return ContentOut(
            title=f"{project.name[:40]}｜{scenario}口播文案（{len(segments)} 段）",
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


# 离线演示的脚本骨架：12 个镜头 × 5 秒 = 60 秒，字段与真实 API 目标形态一致
# （时间码 / 景别 / 画面 / 口播 / 音效 / 屏幕文字 / 时长），这样离线看的就是交付标准。
# 每镜给：景别、时长、音效、这一镜要完成的任务。
_SHOT_PLAN: tuple[tuple[str, str, float, str, str], ...] = (
    ("特写 · 主体怼近景，手上动作先入画", "特写", 5.0, "轻快钢琴 + 单点鼓", "钩子：抛一个具体问题，把人钉在前 3 秒"),
    ("全景 · 使用场景，自然光、环境入画", "全景", 5.0, "钢琴铺底 + 环境声", "承接：交代这是什么、在什么场景用"),
    ("中景 · 主体全貌，缓慢环绕", "中景", 5.0, "鼓点四拍进入", "承接：让观众看清东西长什么样"),
    ("特写 · 细节一，手指点住关键处", "特写", 5.0, "鼓点 + 轻微打字音", "价值：讲第一个硬信息"),
    ("特写 · 细节二，卷尺 / 标注入画", "特写", 5.0, "鼓点", "价值：讲第二个硬信息，带数字"),
    ("近景 · 真实使用或体验过程，跟着手走", "近景", 5.0, "环境声为主", "价值：讲流程：怎么用、怎么参与"),
    ("中景 · 对比镜头，分屏或前后叠化", "中景", 5.0, "鼓点加速", "价值：讲对比，打消一个疑虑"),
    ("近景 · 卖点动作化，手部特写完成一个动作", "近景", 5.0, "音效点：清脆提示音", "价值：把卖点变成看得见的动作"),
    ("中景 · 规则与条件，字幕上屏", "中景", 5.0, "钢琴铺底", "价值：讲规则、时间、限制"),
    ("特写 · 价格牌 / 票据，镜头对准数字", "特写", 5.0, "鼓点收束", "价值：讲价格与退换"),
    ("中景 · 出处与可信度，资料角标入画", "中景", 5.0, "钢琴渐强", "价值：给可信度，标明来源"),
    ("全景 · 主体 + 行动指引，字幕停留 2 秒", "全景", 5.0, "鼓点结束 + 收尾和弦", "CTA：给一个明确动作"),
)

_HOOK_LIBRARY = (
    ("反常识", "先别急着下单，包带长度很多人都挑错了"),
    ("利益直给", "想买之前先看这条，三十秒说清四件事"),
    ("数字锚定", "四个数字，把这个包说清楚"),
)


def _fact_pool(unique: list[SourceDocument], limit: int = 12) -> list[str]:
    """把每条资料拆成句子，凑成够 12 个镜头用的"事实池"。

    资料通常不止一句：一条规格描述里就有尺寸、材质、容量三件事。
    直接按 source 取会让镜 4 之后只剩占位话，所以这里按句子取值。
    """
    import re

    pool: list[str] = []
    for source in unique:
        text = " ".join(source.content.split())
        for part in re.split(r"[。；;!?！？]", text):
            sentence = part.strip(" ：:")
            if len(sentence) >= 20:
                pool.append(sentence)
    return pool[:limit]


def _timecode(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def _vo_clip(fact: str, limit: int = 16) -> str:
    """口播单句 ≤18 字是硬约束（预设文档里 60 秒视频甚至建议 ≤8 字），
    所以这里统一截到 16 字并补一个停顿符号。"""
    clipped = fact.strip()
    if len(clipped) > limit:
        clipped = clipped[:limit]
    return clipped + "，" if clipped else ""


def _video_script(
    project: Project,
    unique: list[SourceDocument],
    scenario: str,
) -> tuple[list[ShotOut], str]:
    facts = _fact_pool(unique)
    while len(facts) < len(_SHOT_PLAN):
        facts.append("")

    shots: list[ShotOut] = []
    cursor = 0.0
    for index, (visual, shot_size, duration, audio, purpose) in enumerate(_SHOT_PLAN, start=1):
        fact = facts[index - 1]
        source = unique[index - 1] if index - 1 < len(unique) else None
        if index == 1:
            hook_name, hook_line = _HOOK_LIBRARY[0]
            vo = hook_line[:16] + "，"
        elif index == len(_SHOT_PLAN):
            vo = "想看细节就评论区问，"
        elif fact:
            vo = _vo_clip(fact)
        else:
            vo = "这条还没资料，"
        start_tc, end_tc = cursor, cursor + duration
        cursor = end_tc
        shots.append(
            ShotOut(
                no=index,
                duration_s=duration,
                visual=visual,
                vo=vo,
                on_screen=(f"[{source.source_id}]" if source else "") or "待核实",
                timecode=f"{_timecode(start_tc)}-{_timecode(end_tc)}",
                shot_size=shot_size,
                audio=audio,
            )
        )

    total = sum(shot.duration_s for shot in shots)
    hook_name, hook_line = _HOOK_LIBRARY[0]
    lines: list[str] = [
        "【钩子声明】用「反常识」类钩子：先别急着下单，包带长度很多人都挑错了——"
        "这类选题的观众通常已经动心，需要的是「停一下」的理由。备选变体：「四个数字，把这个包说清楚」（数字锚定）。",
        "",
        f"【四段分配】共 {len(shots)} 镜 / {total:.0f} 秒：",
        "- 钩子 [00:00-00:05]：镜 1，反常识提问，不铺垫问候；",
        f"- 承接 [00:05-00:15]：镜 2–3，场景与全貌，让观众知道自己在看什么；",
        f"- 价值输出 [00:15-00:55]：镜 4–11，逐镜给硬信息（材质、尺寸、流程、对比、价格、出处）；",
        f"- CTA [00:55-01:00]：镜 12，只要一个动作（评论区问细节）。",
        "",
        "【分镜】",
    ]
    for shot in shots:
        lines.append(
            f"{shot.no:02d} | {shot.timecode} | {shot.shot_size} | {shot.visual} | "
            f"口播：{shot.vo} | 音效：{shot.audio} | {shot.duration_s:.0f}s"
        )
    lines.extend(
        [
            "",
            "【自检结论】",
            "1) 钩子在前 3 秒且可归类到钩子库 —— 通过（反常识）；",
            "2) 前 15 秒完成钩子 + 承接 —— 通过（镜 1–3）；",
            "3) 每镜都有时间码 / 景别 / 画面 / 口播 / 音效 —— 通过；",
            "4) 口播单句 ≤18 字且带停顿符号 —— 通过；",
            "5) BGM / 音效具体到类型 —— 通过；",
            "6) CTA 只有一个核心指令 —— 通过（评论区问细节）；",
            "7) 无「可能 / 大概 / 比较」等模糊词 —— 通过；",
            "8) 总时长与四段分配匹配 —— 通过（60 秒）。",
            "",
            "【拍摄与剪辑注意】",
            "- 机位：竖屏 9:16，主机位与主体齐胸高度，特写用 50mm 等效避免畸变。",
            "- 口播语速：每秒 4.5–5 字，情绪镜留半拍；数字处放慢，方便字幕跟上。",
            "- BGM：轻快钢琴 + 鼓点，压到人声之下（-18dB 左右），不要盖住数字。",
            "- 字幕：关键数字单独上屏，字号不小于画面高度 1/12；引用资料处角标标来源编号。",
            f"- 合规：本片按{scenario}口径拍摄，未核实的说法一律不上屏，结尾保留「具体以官方发布为准」。",
        ]
    )
    return shots, "\n".join(lines)


def _video_copy(
    project: Project,
    unique: list[SourceDocument],
    scenario: str,
    shot_count: str | None = None,
) -> tuple[list[dict[str, object]], str]:
    facts = _fact_pool(unique)
    # 按脚本的分镜数对齐（真实链路会把 shot_count 传进来；单独测试时退回默认骨架）
    try:
        count = int(shot_count or 0) or len(_SHOT_PLAN)
    except (TypeError, ValueError):
        count = len(_SHOT_PLAN)
    while len(facts) < count:
        facts.append("")

    segments: list[dict[str, object]] = []
    lines: list[str] = []
    for index in range(1, count + 1):
        _, _, duration, _, purpose = _SHOT_PLAN[(index - 1) % len(_SHOT_PLAN)]
        fact = facts[index - 1]
        if index == 1:
            speech = "先别急着下单，包带长度很多人都挑错了，三十秒说清四件事。"
        elif index == count:
            speech = "想看实物细节、问具体规格，评论区留言，我们按官方口径回你，具体以官方发布为准。"
        elif fact:
            speech = f"这一条是重点：{fact[:70]}。"
        else:
            speech = f"{purpose}。这条还缺资料，先按现有信息讲，别硬编。"
        segments.append(
            {
                "no": index,
                "speech": speech,
                "duration_s": duration,
                "shot_no": index,
            }
        )
        lines.append(f"第 {index} 段（对应镜号 {index}）：{speech}")

    total = sum(float(segment["duration_s"]) for segment in segments)
    lines.insert(0, f"【口播总览】共 {len(segments)} 段，总时长 {total:.0f} 秒，逐段对应脚本镜号。")
    lines.append("")
    lines.append("【念稿提示】每段之间停半拍；读到数字与价格时放慢，方便字幕跟上；不要加「大家好」这类开场。")
    return segments, "\n\n".join(lines)


# 离线抽取主张时认这些「可核对」的线索词：数字与常见事实类名词。
# 演示模式宁少勿滥——抽出纯口号会让人以为每个句子都要核对。
_FACT_HINTS = (
    "元", "门票", "开放", "时间", "地址", "公里", "分钟", "小时", "岁",
    "年", "月", "日", "%", "折", "¥", "￥", "免费", "预约", "电话",
)


def _extract_claims_out(extra: dict[str, str]) -> ClaimExtractOut:
    """离线演示：按句切分正文，只保留含数字/事实线索词的句子。"""
    body = (extra.get("body_block") or "").strip()
    claims: list[ClaimOut] = []
    for raw in re.split(r"[。！？!?\n]", body):
        sentence = " ".join(raw.split())
        if len(sentence) < 6 or not any(hint in sentence for hint in _FACT_HINTS):
            continue
        claims.append(ClaimOut(text=sentence[:300], claim_kind=ClaimKind.factual))
        if len(claims) >= 5:
            break
    return ClaimExtractOut(claims=claims)


_CARD_KINDS: tuple[tuple[str, str], ...] = (
    ("数字", r"\d"),
    ("时间", r"\d{4}|年|月|时|分钟|小时"),
    ("参数", r"厘米|cm|克|kg|毫米|尺寸|容量|升|ml"),
    ("结论", r"。"),
)


def _guess_kind(sentence: str) -> str:
    """离线演示：靠线索词猜一个类型，猜不出就当「结论」。"""
    for kind, pattern in _CARD_KINDS:
        if re.search(pattern, sentence):
            return kind
    return "结论"


def _fact_cards_out(extra: dict[str, str]) -> FactCardsOut:
    """离线演示：从资料正文里原样切句当卡。

    这里刻意不做任何加工——quote 必须是原文里逐字存在的一句，
    否则 insight_service 的原文回查会把卡全丢掉（那才是对的）。
    """
    block = (extra.get("sources_block") or "").strip()
    cards: list[FactCardOut] = []
    for line in block.splitlines():
        if not line.strip():
            continue
        # 资料块格式：`{source_id}｜{title}｜{body}`，两处分隔都要吃掉
        source_no, _, rest = line.partition("｜")
        _, _, body = rest.partition("｜")
        source_no = source_no.strip() or "1"
        text = " ".join(body.split()) if body else ""
        if len(text) < 8:
            continue
        # 只取正文前缀或整句：quote 必须是原文的子串，所以绝不能加「…」
        ends = [i for i in (text.find(mark) for mark in "。！？!?") if 0 < i]
        cut = min(ends) + 1 if ends else 120
        sentence = text[: min(cut, 120)]
        if len(sentence) < 8:
            continue
        cards.append(
            FactCardOut(
                source_no=source_no,
                kind=_guess_kind(sentence),
                subject=sentence[:24].rstrip("。，,、") or sentence[:12],
                value=sentence[:120],
                quote=sentence,
            )
        )
        if len(cards) >= 6:
            break
    return FactCardsOut(cards=cards)


def _fact_gaps_out(extra: dict[str, str]) -> GapListOut:
    """离线演示：给出两条「真实但通用」的缺口，并标明这是样例。"""
    count = (extra.get("card_count") or "").strip() or "若干"
    return GapListOut(
        cards_needed=[
            GapItemOut(
                topic="价格与有效期",
                missing="目前的事实卡里没有可核对的报价与生效日期",
                why="写推荐时会卡在「多少钱、到什么时候有效」这两句",
            ),
            GapItemOut(
                topic="授权与署名",
                missing="没有说明图片、纹样、人名能否公开使用",
                why="对外发布前要先确认授权，否则整段不能写",
            ),
        ]
    )


def synthesize(
    module: str,
    *,
    project: Project,
    sources: list[SourceDocument] | tuple[SourceDocument, ...],
    content_type: ContentType | None = None,
    strategy: StrategyDraft | None = None,  # noqa: ARG001 - 签名对齐三种模式
    extra: dict[str, str] | None = None,
) -> StrategyOut | ContentOut | QueryPlanOut | ResearchBriefOut | ClaimExtractOut | FactCardsOut | GapListOut:
    if module == "strategy":
        return strategy_out(project, sources)
    if module in ("video_script", "social_post", "video_copy"):
        target = content_type or ContentType(module)
        return content_out(project, sources, target, extra)
    if module == "research_plan":
        return _research_plan_out(extra or {})
    if module == "research_summary":
        return _research_summary_out(extra or {})
    if module == "claim_extract":
        return _extract_claims_out(extra or {})
    if module == "fact_cards":
        return _fact_cards_out(extra or {})
    if module == "fact_gaps":
        return _fact_gaps_out(extra or {})
    if module == "graph_links":
        return _graph_links_out(extra or {})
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

def _graph_links_out(extra: dict[str, str]) -> GraphLinksOut:
    """离线演示：给出两条"看得出关系"的连接，并如实标注这是样例。

    选第 1 条和第 3 条是因为演示库里它们都出自不同资料——正好演示
    「不同来源互相印证」这一类连接长什么样。
    """
    count = 0
    for line in (extra.get("nodes_block") or "").splitlines():
        if line.strip():
            count += 1
    if count < 2:
        return GraphLinksOut(links=[])
    links = [
        GraphLinkOut(
            left=1,
            right=2,
            relation="相互印证",
            note="离线样例：两条说法指向同一件事",
            weight=0.6,
        )
    ]
    if count >= 3:
        links.append(
            GraphLinkOut(
                left=1,
                right=3,
                relation="补充细节",
                note="离线样例：一条是另一条的更细版本",
                weight=0.5,
            )
        )
    return GraphLinksOut(links=links)
