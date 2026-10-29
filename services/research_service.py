"""AI 查资料：搜索 → 读正文 → 总结成一条可入库的资料。

和 `search_service` 的分工：
- `search_service` 只做"给一个词，拿一页候选"，人自己决定要不要点开；
- 本文件做完整的一轮：模型先把问题拆成检索词，抓回正文，再依据正文写摘要，
  最后交回来一条**带出处**的资料草稿，人改完再入库。

为什么摘要必须附网页清单：需求书 §7 的红线是"事实性主张要能追到来源"。
这里生成的资料会带着 `[W1] … url` 的出处表一起入库，后面方案里的主张引用它时，
审核人可以直接点回原网页核对。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Sequence
from uuid import uuid4

from core.enums import ContentType
from core.llm_io import QueryPlanOut, ResearchBriefOut
from core.schemas import Project, SourceDocument, StrategyDraft
from services.search_service import (
    SearchError,
    SearchHit,
    fetch_page,
    search_web,
)

__all__ = [
    "ResearchDoc",
    "ResearchError",
    "ResearchResult",
    "run_research",
]

PER_QUERY_LIMIT = 4
FETCH_TOP_N = 3
WEB_CONTENT_LIMIT = 2500
SUMMARY_TITLE_LIMIT = 60


class ResearchError(RuntimeError):
    """一轮研究失败；`message_zh` 可直接显示给用户。"""

    def __init__(self, message_zh: str) -> None:
        super().__init__(message_zh)
        self.message_zh = message_zh


@dataclass(frozen=True, slots=True)
class ResearchDoc:
    """一篇参与总结的网页。`fetched` 为假时 `content` 退回到检索摘要。"""

    index: int
    url: str
    title: str
    content: str
    fetched: bool = True
    note: str = ""

    @property
    def label(self) -> str:
        return f"W{self.index}"


@dataclass(frozen=True, slots=True)
class ResearchResult:
    question: str
    queries: tuple[str, ...]
    docs: tuple[ResearchDoc, ...]
    brief: ResearchBriefOut
    provider: str
    elapsed_ms: int
    searched_count: int = 0
    note: str = ""

    @property
    def used_docs(self) -> tuple[ResearchDoc, ...]:
        """模型点名用到的网页；它没点名（或点了不存在的编号）时退回全部。"""
        wanted = {item.strip().upper().lstrip("[W").rstrip("]") for item in self.brief.used_ids}
        picked = tuple(doc for doc in self.docs if str(doc.index) in wanted)
        return picked or self.docs

    @property
    def title(self) -> str:
        text = " ".join(self.question.split())
        return text[:SUMMARY_TITLE_LIMIT] + ("…" if len(text) > SUMMARY_TITLE_LIMIT else "")

    def as_source_text(self) -> str:
        """入库正文：先说清"这是模型整理的"，再给摘要、要点、待核实与网页出处。"""
        parts: list[str] = [
            f"（AI 检索整理，依据 {len(self.used_docs)} 篇网页正文；未逐条人工核实，"
            "引用其中的数字/日期/价格前请点开出处核对）",
            self.brief.summary.strip(),
        ]
        if self.brief.key_points:
            parts.append("关键要点：\n" + "\n".join(f"- {p.strip()}" for p in self.brief.key_points))
        if self.brief.caveats:
            parts.append("仍需核实：\n" + "\n".join(f"- {c.strip()}" for c in self.brief.caveats))
        if self.queries:
            parts.append("检索词：" + " / ".join(self.queries))
        if self.used_docs:
            parts.append(
                "网页出处：\n"
                + "\n".join(
                    f"[{doc.label}] {doc.title or '（无标题）'} — {doc.url}"
                    for doc in self.used_docs
                )
            )
        return "\n\n".join(parts)


def _web_block(docs: Sequence[ResearchDoc]) -> str:
    blocks: list[str] = []
    for doc in docs:
        body = doc.content if len(doc.content) <= WEB_CONTENT_LIMIT else (
            doc.content[:WEB_CONTENT_LIMIT] + "\n…（已截断）"
        )
        blocks.append(f"[{doc.label}] {doc.title or '（无标题）'}\n链接：{doc.url}\n{body}")
    return "\n\n".join(blocks) if blocks else "（没有抓到任何正文）"


def _dedupe(hits: Sequence[SearchHit]) -> list[SearchHit]:
    seen: set[str] = set()
    out: list[SearchHit] = []
    for hit in hits:
        key = (hit.url or hit.title).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(hit)
    return out


def _fallback_brief(question: str, docs: Sequence[ResearchDoc]) -> ResearchBriefOut:
    """模型总结失败时的兜底：把检索摘要原样交出去，并说清"没有经过模型整理"。"""
    lines = [f"{doc.title}：{doc.content[:200]}".strip() for doc in docs if doc.content.strip()]
    return ResearchBriefOut(
        summary=(
            f"（模型总结失败，下面是检索摘要原文，未经整理）关于「{question}」：\n"
            + "\n".join(lines[:3] or ["没有可用摘要。"])
        ),
        key_points=[],
        caveats=["这一条没有经过模型整理，只是检索结果的摘要，请直接看网页出处。"],
        used_ids=[str(doc.index) for doc in docs],
    )


def run_research(
    settings,
    llm,
    *,
    project: Project,
    question: str,
    sources: Sequence[SourceDocument] = (),
    strategy: StrategyDraft | None = None,
    content_type: ContentType | None = None,
    max_queries: int = 2,
    per_query: int = PER_QUERY_LIMIT,
    fetch_top: int = FETCH_TOP_N,
    transport=None,
) -> ResearchResult:
    """跑一轮"拆词 → 检索 → 抓正文 → 总结"。失败一律抛 `ResearchError`。"""
    text = " ".join(question.split())
    if not text:
        raise ResearchError("先写一句要查什么，例如「博山琉璃体验课的价格和时长」。")
    if not settings.search_enabled:
        raise ResearchError(
            "联网检索还没开：到侧栏「模型连接 → 检索服务」选一个服务即可（下拉选完就生效）。"
        )

    started = time.perf_counter()
    note = ""

    # 1) 拆检索词；模型这一步失败不算致命，直接用原问题当检索词。
    try:
        plan = llm.generate_json(
            "research_plan",
            out_model=QueryPlanOut,
            project=project,
            sources=list(sources),
            strategy=strategy,
            content_type=content_type,
            idempotency_key=f"research-plan-{uuid4().hex[:12]}",
            extra={"question": text},
        )
        queries = tuple(q.strip() for q in plan.data.queries if q.strip())[:max_queries]
    except Exception as exc:  # noqa: BLE001 - 任何模型侧失败都退回原问题
        queries = ()
        note = f"拆检索词失败，直接用原问题检索（{type(exc).__name__}）。"
    if not queries:
        queries = (text,)

    # 2) 逐个检索词拿候选，按出现顺序去重。
    hits: list[SearchHit] = []
    errors: list[str] = []
    for query in queries:
        try:
            outcome = search_web(settings, query, max_results=per_query, transport=transport)
            hits.extend(outcome.hits)
        except SearchError as exc:
            errors.append(f"{query}：{exc.message_zh}")
    hits = _dedupe(hits)
    if not hits:
        detail = errors[0] if errors else "服务返回了空结果"
        raise ResearchError(f"没有检索到可用结果（{detail}）。换个说法再试，或直接粘贴资料。")

    # 3) 抓前几篇正文；抓不到就用检索摘要顶上，并在界面上标出来。
    docs: list[ResearchDoc] = []
    for index, hit in enumerate(hits[: max(1, fetch_top)], start=1):
        try:
            page = fetch_page(settings, hit.url, transport=transport)
            docs.append(
                ResearchDoc(index=index, url=hit.url, title=page.title or hit.title,
                            content=page.content)
            )
        except SearchError as exc:
            docs.append(
                ResearchDoc(
                    index=index,
                    url=hit.url,
                    title=hit.title,
                    content=hit.snippet or "（没有正文）",
                    fetched=False,
                    note=exc.message_zh,
                )
            )

    # 4) 依据正文写摘要。
    try:
        brief_run = llm.generate_json(
            "research_summary",
            out_model=ResearchBriefOut,
            project=project,
            sources=list(sources),
            strategy=strategy,
            content_type=content_type,
            idempotency_key=f"research-summary-{uuid4().hex[:12]}",
            extra={"question": text, "web_block": _web_block(docs)},
        )
        brief = brief_run.data
    except Exception as exc:  # noqa: BLE001
        brief = _fallback_brief(text, docs)
        note = (note + " " if note else "") + f"模型总结失败（{type(exc).__name__}），已退回检索摘要原文。"

    elapsed = int((time.perf_counter() - started) * 1000)
    if errors and not note:
        note = "部分检索词失败：" + "；".join(errors[:2])
    return ResearchResult(
        question=text,
        queries=queries,
        docs=tuple(docs),
        brief=brief,
        provider=settings.search_provider,
        elapsed_ms=elapsed,
        searched_count=len(hits),
        note=note,
    )
