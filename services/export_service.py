"""导出：把项目导出成一份**带着风险**的 Markdown。

这一层最容易被做成"生成好看的文件"，所以这里刻意反着做：

1. 待核实项在文件**开头**就要报数，不是塞在附录里等人翻；
2. 每条主张都带状态与已关联来源，"来源已关联"和"人工已确认"在文件里是两列；
3. 演示数据必须显式标注，避免虚构资料被当成真实调研；
4. 导出动作本身写进 `export_record` 与 `review_event`，可回溯是谁在什么时候导出的。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.enums import (
    ActorType,
    ContentType,
    EventAction,
    ExportFormat,
    ReviewStatus,
    TargetType,
)
from core.ids import new_id, utcnow
from core.schemas import (
    Claim,
    ContentDraft,
    ExportRecord,
    Project,
    ReviewEvent,
    SourceDocument,
    StrategyDraft,
    as_dict,
)
from config.settings import ROOT
from services.errors import ServiceError

DEFAULT_ACTOR_LABEL = "local_user"
FILE_SAFE = re.compile(r"[^A-Za-z0-9._-]")

TYPE_ZH = {
    "intangible_heritage": "非遗",
    "local_tourism": "文旅",
    "cultural_product": "文创",
    "other": "其他",
}
# 导出部件：让用户在 ④ 页勾选"这次要哪些"，而不是只能整包导出。
# 章节号仍按固定槽位（2 脚本 / 3 口播 / 4 社交 / 5 来源 / 6 待核实 / 7 审核 / 8 说明），
# 少勾一类就空着，不同项目的导出件章节号一致，便于横向比对。
PART_STRATEGY = "strategy"
PART_VIDEO = "video"
PART_COPY = "copy"
PART_POST = "post"
PART_SOURCES = "sources"
PART_PENDING = "pending"
PART_EVENTS = "events"

PARTS: tuple[str, ...] = (
    PART_STRATEGY,
    PART_VIDEO,
    PART_COPY,
    PART_POST,
    PART_SOURCES,
    PART_PENDING,
    PART_EVENTS,
)
PARTS_ZH = {
    PART_STRATEGY: "传播策略",
    PART_VIDEO: "短视频脚本",
    PART_COPY: "配套口播文案",
    PART_POST: "社交文案",
    PART_SOURCES: "来源清单",
    PART_PENDING: "待核实清单",
    PART_EVENTS: "审核记录",
}
DEFAULT_PARTS: frozenset[str] = frozenset(PARTS)

CONTENT_ZH = {
    "short_video_script": "短视频脚本",
    "video_copy": "视频口播文案",
    "social_post": "社交平台文案",
}
STATUS_ZH = {
    "needs_review": "待核实",
    "human_confirmed": "已人工确认",
    "rejected": "已驳回",
}
ACTION_ZH = {
    "generated": "生成",
    "edited": "人工编辑",
    "marked_reviewed": "审核",
    "exported": "导出",
}
ACTOR_ZH = {"ai": "AI", "human": "人工", "system": "系统"}
TARGET_ZH = {
    "project": "项目",
    "source": "资料",
    "strategy": "策略",
    "content": "内容",
    "claim": "主张",
    "export": "导出文件",
}


@dataclass(frozen=True, slots=True)
class ExportDoc:
    """导出文档的内存形态：先能预览，再决定落盘。"""

    project: Project
    markdown: str
    sources: tuple[SourceDocument, ...]
    strategy_version: int | None
    video_version: int | None
    copy_version: int | None
    post_version: int | None
    pending: tuple[tuple[str, int, Claim], ...]
    total_claim_count: int
    has_demo_source: bool
    parts: tuple[str, ...] = ()

    @property
    def pending_count(self) -> int:
        return len(self.pending)


@dataclass(frozen=True, slots=True)
class ExportResult:
    doc: ExportDoc
    record: ExportRecord
    event: ReviewEvent
    path: Path

    @property
    def filename(self) -> str:
        return self.path.name


def safe_filename(
    project_id: str,
    *,
    strategy: int | None,
    video: int | None,
    copy: int | None = None,
    post: int | None = None,
    ts: str | None = None,
) -> str:
    """`{project_id}_{YYYYMMDD-HHMMSS}_s{sv}-v{vv}-c{cv}-p{pv}.md`（01 §11 文件名规则）。

    四个版本都进文件名：只写三个时，两版口播稿会撞成同名（F-19）。
    `ts` 只为测试注入固定时间用（真实调用不传，取当前时间）。
    """
    stamp = ts or datetime.now().strftime("%Y%m%d-%H%M%S")

    def num(value: int | None) -> str:
        return str(value) if value else "0"

    raw = (
        f"{project_id}_{stamp}_s{num(strategy)}-v{num(video)}"
        f"-c{num(copy)}-p{num(post)}.md"
    )
    return FILE_SAFE.sub("_", raw)[:96]


def _fmt_time(value: datetime) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M")


def _cell(text: str) -> str:
    """表格单元格：竖线会拆列、换行会拆行，统一压平。"""
    return (text or "").replace("|", "／").replace("\n", " ").strip()


def _as_dict(item: object) -> dict:
    return as_dict(item)


def _claims_table(claims: list[Claim], sources: dict[str, str]) -> str:
    if not claims:
        return "_本版没有提取到事实性主张。_\n"
    lines = [
        "| 序号 | 主张 | 状态 | 已关联来源 | 备注 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for claim in claims:
        refs = "、".join(
            f"{sid}《{sources.get(sid, '来源已删除')}》" for sid in claim.candidate_source_ids
        ) or "—"
        note = _cell(claim.reviewer_note) or "—"
        mark = {"needs_review": "🟡", "human_confirmed": "🟢", "rejected": "🔴"}[claim.review_status.value]
        lines.append(
            f"| {claim.seq} | {_cell(claim.text)} | {mark} {STATUS_ZH[claim.review_status.value]} "
            f"| {_cell(refs)} | {note} |"
        )
    return "\n".join(lines) + "\n"


def _strategy_section(strategy: StrategyDraft | None) -> str:
    if strategy is None:
        return "## 1 传播策略\n\n_尚未生成策略。_\n"
    parts = [f"## 1 传播策略（v{strategy.version}）\n"]

    parts.append("\n### 1.1 传播目标\n")
    parts.append(f"{strategy.objective.strip() or '—'}\n")

    parts.append("\n### 1.2 受众洞察\n")
    parts.append("> 带〔假设〕标记的条目是推断，未经真实受众访谈验证。\n\n")
    if strategy.audience_insights:
        for item in strategy.audience_insights:
            data = _as_dict(item)
            tag = "〔假设，待验证〕 " if data.get("is_assumption", True) else ""
            parts.append(f"- {tag}{data.get('text', '')}\n")
    else:
        parts.append("_无_\n")

    parts.append("\n### 1.3 核心信息\n")
    if strategy.key_messages:
        for item in strategy.key_messages:
            data = _as_dict(item)
            priority = data.get("priority")
            tail = f"（优先级 {priority}）" if priority not in (None, "") else ""
            parts.append(f"- {data.get('text', '')}{tail}\n")
    else:
        parts.append("_无_\n")

    parts.append("\n### 1.4 内容支柱\n")
    if strategy.content_pillars:
        for item in strategy.content_pillars:
            data = _as_dict(item)
            parts.append(f"- **{data.get('name', '')}**：{data.get('angle', '')}\n")
    else:
        parts.append("_无_\n")

    parts.append("\n### 1.5 渠道计划\n")
    if strategy.channel_plan:
        for item in strategy.channel_plan:
            data = _as_dict(item)
            parts.append(
                f"- **{data.get('platform', '')}** · 频次 {data.get('cadence', '')}："
                f"{data.get('note', '')}\n"
            )
    else:
        parts.append("_无_\n")

    parts.append("\n### 1.6 执行清单\n")
    if strategy.execution_checklist:
        for i, item in enumerate(strategy.execution_checklist, start=1):
            data = _as_dict(item)
            parts.append(
                f"{i}. {data.get('step', '')} — 责任：{data.get('owner', '')}；"
                f"时间：{data.get('due_hint', '')}\n"
            )
    else:
        parts.append("_无_\n")

    parts.append("\n### 1.7 仍需补充的信息\n")
    if strategy.missing_information:
        for item in strategy.missing_information:
            parts.append(f"- {item}\n")
    else:
        parts.append("_无（模型未声明缺口，不代表资料已充分）_\n")
    return "".join(parts)


def _content_section(index: int, draft: ContentDraft | None, claims: list[Claim], sources: dict[str, str]) -> str:
    title = f"## {index} {CONTENT_ZH[draft.content_type.value]}" if draft else ""
    if draft is None:
        return f"{title}\n\n_尚未生成。_\n"
    parts = [f"{title}（v{draft.version}）\n"]
    parts.append(f"\n### {index}.1 标题\n\n{draft.title.strip() or '—'}\n")
    parts.append(f"\n### {index}.2 正文\n\n{draft.body.strip()}\n")

    sections = draft.structured_sections or {}
    if draft.content_type.value == "short_video_script" and sections.get("shots"):
        parts.append(f"\n### {index}.3 分镜\n")
        # 列与预设文档的「分镜表最小字段集」一致：镜号 / 时间码 / 景别 / 画面 / 口播 / 音效 / 时长
        parts.append(
            "| 镜号 | 时间码 | 景别 | 画面 | 口播 | 音效/BGM | 时长(s) |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
        )
        for shot in sections["shots"]:
            data = _as_dict(shot)
            parts.append(
                f"| {data.get('no', '')} | {_cell(str(data.get('timecode', '') or '—'))} "
                f"| {_cell(str(data.get('shot_size', '') or '—'))} "
                f"| {_cell(str(data.get('visual', '')))} "
                f"| {_cell(str(data.get('vo', '')))} "
                f"| {_cell(str(data.get('audio', '') or '—'))} "
                f"| {data.get('duration_s', '')} |\n"
            )
    if draft.content_type.value == "video_copy" and sections.get("segments"):
        parts.append(f"\n### {index}.3 分段口播\n")
        rows = [f"| 段 | 对应镜号 | 时长(s) | 口播 |", "| --- | --- | --- | --- |"]
        for segment in sections["segments"]:
            data = segment if isinstance(segment, dict) else {}
            rows.append(
                "| "
                + " | ".join(
                    [
                        _cell(str(data.get("no", ""))),
                        _cell(str(data.get("shot_no", ""))),
                        _cell(str(data.get("duration_s", ""))),
                        _cell(str(data.get("speech", ""))),
                    ]
                )
                + " |"
            )
        parts.append("\n".join(rows) + "\n")

    if draft.content_type.value == "social_post" and sections.get("hashtags"):
        tags = " ".join(f"#{tag.lstrip('#')}" for tag in sections["hashtags"])
        parts.append(f"\n### {index}.3 话题标签\n\n{tags}\n")

    parts.append(f"\n### {index}.4 主张、来源与审核状态\n\n")
    parts.append(_claims_table(claims, sources))
    return "".join(parts)


def _sources_section(sources: tuple[SourceDocument, ...], index: int = 4) -> str:
    parts = [f"## {index} 来源清单\n\n"]
    if not sources:
        return "".join(parts) + "_没有录入任何资料——本文件的所有主张都无从核实。_\n"
    parts.append("| source_id | 标题 | 类型 | 演示数据 |\n| --- | --- | --- | --- |\n")
    for source in sources:
        demo = "是（虚构演示资料）" if source.is_demo_data else "否"
        parts.append(f"| {source.source_id} | {_cell(source.title)} | {source.source_type.value} | {demo} |\n")
    return "".join(parts)


def _pending_section(
    doc_claims: list[tuple[str, int, Claim]], index: int = 5
) -> str:
    parts = [f"## {index} 待核实清单\n\n"]
    if not doc_claims:
        return "".join(parts) + "本版无待核实项。\n"
    parts.append(
        f"**本版仍有 {len(doc_claims)} 条主张未经人工确认**，不得作为事实依据对外引用。\n\n"
    )
    parts.append("| 内容类型 | 版本 | 序号 | 主张 | 已关联来源 | 备注 |\n| --- | --- | --- | --- | --- | --- |\n")
    for type_zh, version, claim in doc_claims:
        refs = "、".join(claim.candidate_source_ids) or "—"
        parts.append(
            f"| {type_zh} | v{version} | {claim.seq} | {_cell(claim.text)} | {_cell(refs)} "
            f"| {_cell(claim.reviewer_note) or '—'} |\n"
        )
    return "".join(parts)


def _code(value: object) -> str:
    """枚举取 .value，普通字符串原样返回。

    `ReviewEvent.before_status/after_status` 在领域模型里是 `str`（不是枚举），
    而其它字段是 StrEnum——渲染层如果一律 `x.value`，一遇到审核事件就崩。
    """
    return value.value if hasattr(value, "value") else str(value)


def _events_section(
    events: list[ReviewEvent],
    content_names: dict[str, str] | None = None,
    index: int = 6,
) -> str:
    content_names = content_names or {}
    parts = [f"## {index} 审核记录\n\n"]
    if not events:
        return "".join(parts) + "_无记录。_\n"
    parts.append("| 时间 | 动作 | 目标 | 状态变化 | 执行者 | 备注 |\n| --- | --- | --- | --- | --- | --- |\n")
    for event in events:
        change = ""
        if event.before_status or event.after_status:
            before = STATUS_ZH.get(_code(event.before_status), "—") if event.before_status else "—"
            after = STATUS_ZH.get(_code(event.after_status), "—") if event.after_status else "—"
            change = f"{before} → {after}"
        target = _code(event.target_type)
        if target == "content":
            target = content_names.get(event.target_id, "content")
        actor = ACTOR_ZH.get(_code(event.actor_type), _code(event.actor_type))
        if event.actor_type is ActorType.human:
            actor = f"{actor}（{_cell(event.actor_label)}）"
        parts.append(
            f"| {_fmt_time(event.created_at)} | {ACTION_ZH.get(_code(event.action), _code(event.action))} "
            f"| {target} v{event.target_version or '-'} "
            f"| {change or '—'} | {actor} | {_cell(event.note) or '—'} |\n"
        )
    return "".join(parts)


def _pick_versioned(items, version: int | None, label: str):
    """按版本号挑一版；None 表示最新。挑不到就报中文错，不做静默回退。"""
    if version is None:
        return items[0] if items else None
    for item in items:
        if item.version == version:
            return item
    raise ServiceError(f"{label}没有 v{version} 这一版，请刷新页面重新选择。")


def build_markdown(
    project_id: str,
    *,
    repo,
    parts: frozenset[str] | None = None,
    strategy_version: int | None = None,
    video_version: int | None = None,
    copy_version: int | None = None,
    post_version: int | None = None,
) -> ExportDoc:
    """组装导出文档（不落盘）。UI 预览与真正导出共用这一个函数。

    `parts` 决定导出哪些部件（默认全含）；章节号是固定槽位，少一类就空着。
    四个 `*_version` 决定每一块取哪一版（None = 最新）——导出"上周那一版脚本"是
    真实需求：文案改坏了要能拿回上一版去发，所以版本必须可选、且要选得对。
    """
    chosen = frozenset(parts) if parts is not None else DEFAULT_PARTS
    # 待核实清单不是可选项：它是这份文件的底线，永远附在正文之后。
    # 用 `rendered` 判断渲染哪些节，`doc.parts` 也按它如实回填——读者打开文件就能看到第 6 节。
    rendered = chosen | {PART_PENDING}
    project = repo.get_project(project_id)
    if project is None:
        raise ServiceError(f"项目不存在：{project_id}")

    sources = tuple(repo.list_sources(project_id))
    source_titles = {s.source_id: s.title for s in sources}
    strategies = repo.list_strategies(project_id)
    strategy = _pick_versioned(strategies, strategy_version, "传播策略")

    contents = repo.list_contents(project_id)
    by_type: dict[ContentType, list] = {}
    for draft in sorted(contents, key=lambda d: d.version, reverse=True):
        by_type.setdefault(draft.content_type, []).append(draft)

    video = _pick_versioned(by_type.get(ContentType.short_video_script, []), video_version, "短视频脚本")
    video_copy = _pick_versioned(by_type.get(ContentType.video_copy, []), copy_version, "视频文案")
    post = _pick_versioned(by_type.get(ContentType.social_post, []), post_version, "社交文案")
    video_claims = repo.claims_for_content(video.id) if video else []
    copy_claims = repo.claims_for_content(video_copy.id) if video_copy else []
    post_claims = repo.claims_for_content(post.id) if post else []
    wanted = {
        ContentType.short_video_script: PART_VIDEO,
        ContentType.video_copy: PART_COPY,
        ContentType.social_post: PART_POST,
    }
    blocks = [
        (draft, claims)
        for draft, claims in (
            (video, video_claims),
            (video_copy, copy_claims),
            (post, post_claims),
        )
        if draft is not None and wanted[draft.content_type] in chosen
    ]

    pending: list[tuple[str, int, Claim]] = []
    for draft, claims in blocks:
        if draft is None:
            continue
        for claim in claims:
            if claim.review_status is ReviewStatus.needs_review:
                pending.append((CONTENT_ZH[draft.content_type.value], draft.version, claim))
    pending.sort(key=lambda item: (item[0], item[1], item[2].seq))

    # 事实状态只统计**本文实际渲染**的主张：没勾的内容块不进文件，也不该进分母；
    # 「已驳回」是人工处理过的负面结论，不是"已确认"，必须单独计。
    rendered_claims = [claim for _draft, claims in blocks for claim in claims]
    confirmed_n = sum(
        1 for claim in rendered_claims if claim.review_status is ReviewStatus.human_confirmed
    )
    rejected_n = sum(
        1 for claim in rendered_claims if claim.review_status is ReviewStatus.rejected
    )
    total_claims = len(rendered_claims)
    has_demo = any(s.is_demo_data for s in sources)

    # 只列出本文真正包含的块：没勾的部件不该出现在"当前版本"里误导读者。
    version_bits: list[str] = []
    if PART_STRATEGY in chosen and strategy is not None:
        version_bits.append(f"策略 v{strategy.version}")
    if PART_VIDEO in chosen and video is not None:
        version_bits.append(f"短视频 v{video.version}")
    if PART_COPY in chosen and video_copy is not None:
        version_bits.append(f"视频文案 v{video_copy.version}")
    if PART_POST in chosen and post is not None:
        version_bits.append(f"文案 v{post.version}")
    if total_claims:
        fact_line = (
            f"- 事实状态：已确认 {confirmed_n} 条 / 待核实 {len(pending)} 条 / 已驳回 {rejected_n} 条"
            f"（共 {total_claims} 条，只统计本文实际导出的内容）\n"
        )
    else:
        fact_line = "- 事实状态：本次没有导出内容稿，文件内没有需要核对的主张\n"

    head = [f"# {project.name} 传播方案\n\n"]
    if pending:
        head.append(
            f"> ⚠️ 本次导出含 **{len(pending)} 条待核实主张**，未作为事实依据；"
            "引用前请逐条核对来源。\n\n"
        )
    if has_demo:
        head.append("> 🧪 本项目的资料为**虚构演示数据**，仅用于展示工作流，不可当作真实调研结论。\n\n")
    head.append(
        f"- 项目类型：{TYPE_ZH.get(project.project_type.value, project.project_type.value)}\n"
        f"- 传播目标：{project.goals.strip() or '—'}\n"
        f"- 目标受众：{project.audiences.strip() or '—'}\n"
        f"- 当前版本：{' / '.join(version_bits) or '—'}\n"
        f"{fact_line}"
        f"- 导出时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}\n"
        f"- 生成方式：CreatorFlow（AI 生成 + 人工审核留痕）\n\n"
    )


    # 章节号固定按"内容类型槽位"分配，缺哪类就空着——这样不同项目的导出件
    # 章节号一致，评委/队友横向比对时不会错位。
    SLOTS = {
        ContentType.short_video_script: 2,
        ContentType.video_copy: 3,
        ContentType.social_post: 4,
    }
    sections_html: list[str] = []
    for draft, claims in blocks:
        sections_html.append(
            _content_section(SLOTS[draft.content_type], draft, claims, source_titles)
        )
        sections_html.append("\n")

    body: list[str] = []
    if PART_STRATEGY in chosen:
        body.extend([_strategy_section(strategy), "\n"])
    body.extend(sections_html)
    if PART_SOURCES in chosen:
        body.extend([_sources_section(sources, 5), "\n"])
    # 第 6 节不可省略：即使没有待核实项也要写出"本版无待核实项"，
    # 否则读者无法区分"确实没有"与"这一节被漏掉了"。
    body.extend([_pending_section(pending, 6), "\n"])
    if PART_EVENTS in chosen:
        body.extend([
            _events_section(
                list(repo.list_events(project_id, limit=200)),
                {
                    d.id: CONTENT_ZH[d.content_type.value]
                    for d in (video, video_copy, post)
                    if d is not None
                },
                7,
            ),
            "\n",
        ])
    body.extend([
        "## 8 说明\n\n"
        "- 本文件的策略与文案由大模型基于项目资料生成，`llm_mode` 见项目内运行记录。\n"
        "- 主张与来源的关联由程序校验（来源必须真实存在），但**来源存在 ≠ 事实已确认**。\n"
        "- 审核状态只能由人工在应用内点击确认，模型无法自行写入。\n"
        "- 未确认的主张在本文中以 🟡 标注，并**始终**汇总在第 6 节「待核实清单」；"
        "请勿将其改写为既定事实。\n",
    ])

    return ExportDoc(
        project=project,
        markdown="".join(head + body),
        sources=sources,
        strategy_version=strategy.version if strategy else None,
        video_version=video.version if video else None,
        copy_version=video_copy.version if video_copy else None,
        post_version=post.version if post else None,
        pending=tuple(pending),
        total_claim_count=total_claims,
        has_demo_source=has_demo,
        parts=tuple(p for p in PARTS if p in rendered),
    )


def allowed_export_roots() -> tuple[Path, ...]:
    """导出目标只允许落在项目目录或用户主目录下。

    导出目录曾经是随手指定的绝对路径（审计 S-04）：一个填错的位置就能
    在系统盘任意目录建文件夹、写 .md。这里把边界收窄到"项目里"和
    "自己的用户目录里"（桌面/文档/下载都在其下），既不挡正常交付，也
    不会往 C:/Windows、Program Files 这类地方写东西。
    """
    return (Path(ROOT).resolve(), Path.home().resolve())


def resolve_export_dir(export_dir: str | Path) -> Path:
    """把用户填的目录变成绝对路径，并检查它确实落在允许的根下面。

    相对路径按项目根目录解释（不按当前工作目录，避免双击启动时位置不同）；
    .. 会在 resolve() 里展开，所以 exports/../../Windows 也会被拦下。
    """
    raw = Path(str(export_dir)).expanduser()
    if not str(raw).strip():
        raise ServiceError("导出目录不能为空：先填一个文件夹，或直接用默认的 exports/。")
    if not raw.is_absolute():
        raw = Path(ROOT) / raw
    folder = raw.resolve()
    roots = allowed_export_roots()
    if not any(folder == root or root in folder.parents for root in roots):
        shown = "、".join(str(root) for root in roots)
        raise ServiceError(
            f"导出目录只能放在项目目录或用户目录下（{shown}），收到：{folder}。"
            "换一个位置再试，例如项目里的 exports/，或桌面上的一个文件夹。"
        )
    if folder.exists() and not folder.is_dir():
        raise ServiceError(f"导出目录指向的是一个文件，不是文件夹：{folder}")
    return folder


def export_markdown(
    project_id: str,
    *,
    repo,
    export_dir: Path,
    parts: frozenset[str] | None = None,
    strategy_version: int | None = None,
    video_version: int | None = None,
    copy_version: int | None = None,
    post_version: int | None = None,
    actor_label: str = DEFAULT_ACTOR_LABEL,
    now: datetime | None = None,
) -> ExportResult:
    """落盘 + 写 `export_record` + 写 `exported` 事件。

    四个 `*_version` 与 `build_markdown` 同义（None = 最新）；文件名里的
    s/v/p 三个数字就是这里选定的版本，事后能一眼看出导出的是哪一版。
    `now` 只为测试注入固定时间用；真实调用不传。
    """
    doc = build_markdown(
        project_id,
        repo=repo,
        parts=parts,
        strategy_version=strategy_version,
        video_version=video_version,
        copy_version=copy_version,
        post_version=post_version,
    )
    folder = resolve_export_dir(export_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ServiceError(f"导出目录创建失败：{folder}（{exc}）。换一个位置再试。") from exc

    name = safe_filename(
        project_id,
        strategy=doc.strategy_version,
        video=doc.video_version,
        copy=doc.copy_version,
        post=doc.post_version,
        ts=(now or datetime.now()).strftime("%Y%m%d-%H%M%S"),
    )
    path = folder / name
    counter = 1
    while path.exists():
        stem = Path(name).stem
        path = folder / f"{stem}_{counter}.md"
        counter += 1

    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(doc.markdown)

    digest = hashlib.sha256(doc.markdown.encode("utf-8")).hexdigest()
    now = utcnow()
    record = ExportRecord(
        id=new_id("export"),
        project_id=project_id,
        export_format=ExportFormat.markdown,
        file_path=str(path),
        file_sha256=digest,
        strategy_version=doc.strategy_version,
        video_version=doc.video_version,
        copy_version=doc.copy_version,
        post_version=doc.post_version,
        pending_claim_count=doc.pending_count,
        total_claim_count=doc.total_claim_count,
        created_at=now,
    )
    event = ReviewEvent(
        id=new_id("review"),
        project_id=project_id,
        target_type=TargetType.export,
        target_id=record.id,
        action=EventAction.exported,
        actor_type=ActorType.human,
        actor_label=actor_label,
        note=f"{path.name}（待核实 {doc.pending_count} 条）",
        created_at=now,
    )
    # 先落盘、再写库：写库失败就把刚写的文件删掉，别留下一条"系统里没有记录、
    # 磁盘上却有文件"的孤儿（审计 F-11）。
    try:
        repo.add_export(record)
        repo.add_event(event)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return ExportResult(doc=doc, record=record, event=event, path=path)

@dataclass(frozen=True, slots=True)
class StrategyExportDoc:
    """只有策略的导出（策略工作台用）：不写正文、不写审核，只把这一版策略落成可发的文档。"""

    project: Project
    strategy: StrategyDraft
    markdown: str


@dataclass(frozen=True, slots=True)
class StrategyExportResult:
    doc: StrategyExportDoc
    record: ExportRecord
    event: ReviewEvent
    path: Path

    @property
    def filename(self) -> str:
        return self.path.name


def build_strategy_markdown(
    project_id: str, *, repo, strategy_id: str | None = None
) -> StrategyExportDoc:
    project = repo.get_project(project_id)
    if project is None:
        raise ServiceError(f"项目不存在：{project_id}")
    strategy = (
        repo.get_strategy(strategy_id) if strategy_id else repo.latest_strategy(project_id)
    )
    if strategy is None:
        raise ServiceError("还没有传播策略：先在「② 策略工作台」生成一版，再导出。")

    lines: list[str] = [f"# {project.name} · 传播策略 v{strategy.version}", ""]
    lines += [
        f"- 项目类型：{TYPE_ZH.get(project.project_type.value, project.project_type.value)}",
        f"- 生成时间：{_fmt_time(strategy.created_at)}",
        f"- 来源：AI 生成（资料 {len(repo.list_sources(project_id))} 条）",
        "",
        "> 本文件是策略稿，不是事实核查结论。策略中的受众判断凡标注「假设」的均未经调研验证；"
        "对外使用前请按资料核实。",
        "",
    ]

    lines += ["## 1 传播目标", "", strategy.objective or "（空）", ""]

    lines += ["## 2 受众洞察（标注为假设）", ""]
    for item in strategy.audience_insights:
        data = _as_dict(item)
        text = str(data.get("text", "")).strip()
        if str(data.get("is_assumption")).lower() in ("true", "1"):
            lines.append(f"- 〔假设，待验证〕 {text}")
        else:
            # 模型有时把"资料里的事实"也塞进受众洞察；这里如实标成依据，
            # 免得读者把"没有标假设"误读成"已经验证过"。
            lines.append(f"- （依据资料）{text}")
    lines.append("")

    lines += ["## 3 核心信息", ""]
    for item in strategy.key_messages:
        data = _as_dict(item)
        lines.append(f"- {data.get('text', '')}（优先级 {data.get('priority', '')}）")
    lines.append("")

    lines += ["## 4 内容支柱", ""]
    for item in strategy.content_pillars:
        data = _as_dict(item)
        lines.append(f"- **{data.get('name', '')}**：{data.get('angle', '')}")
    lines.append("")

    lines += ["## 5 渠道计划", ""]
    for item in strategy.channel_plan:
        data = _as_dict(item)
        lines.append(
            f"- **{data.get('platform', '')}** · 频次 {data.get('cadence', '')}：{data.get('note', '')}"
        )
    lines.append("")

    lines += ["## 6 执行清单", ""]
    for index, item in enumerate(strategy.execution_checklist, start=1):
        data = _as_dict(item)
        lines.append(
            f"{index}. {data.get('step', '')} — 责任：{data.get('owner', '')}；时间：{data.get('due_hint', '')}"
        )
    lines.append("")

    lines += ["## 7 还缺什么信息", ""]
    if strategy.missing_information:
        lines += [f"- {item}" for item in strategy.missing_information]
    else:
        lines.append("- 本版没有标记缺口，但不代表信息已完备。")
    lines.append("")
    lines += ["## 8 说明", "", "本文由 CreatorFlow 依据项目资料生成，未经人工逐条核实；决策前请回到资料原文核对。", ""]

    return StrategyExportDoc(project=project, strategy=strategy, markdown="\n".join(lines))


def export_strategy(
    project_id: str,
    *,
    repo,
    export_dir: Path,
    strategy_id: str | None = None,
    actor_label: str = DEFAULT_ACTOR_LABEL,
    now: datetime | None = None,
) -> StrategyExportResult:
    doc = build_strategy_markdown(project_id, repo=repo, strategy_id=strategy_id)
    folder = resolve_export_dir(export_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ServiceError(f"导出目录创建失败：{folder}（{exc}）。换一个位置再试。") from exc
    name = safe_filename(
        project_id,
        strategy=doc.strategy.version,
        video=None,
        post=None,
        ts=(now or datetime.now()).strftime("%Y%m%d-%H%M%S"),
    )
    path = folder / name
    counter = 1
    while path.exists():
        stem = Path(name).stem
        path = folder / f"{stem}_{counter}.md"
        counter += 1
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(doc.markdown)

    stamp = utcnow()
    record = ExportRecord(
        id=new_id("export"),
        project_id=project_id,
        export_format=ExportFormat.markdown,
        file_path=str(path),
        file_sha256=hashlib.sha256(doc.markdown.encode("utf-8")).hexdigest(),
        strategy_version=doc.strategy.version,
        created_at=stamp,
    )
    event = ReviewEvent(
        id=new_id("review"),
        project_id=project_id,
        target_type=TargetType.strategy,
        target_id=doc.strategy.id,
        target_version=doc.strategy.version,
        action=EventAction.exported,
        actor_type=ActorType.human,
        actor_label=actor_label,
        note=f"策略导出：{path.name}",
        created_at=stamp,
    )
    try:
        repo.add_export(record)
        repo.add_event(event)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return StrategyExportResult(doc=doc, record=record, event=event, path=path)
