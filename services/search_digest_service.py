"""把「普通网页搜索」的结果整理成可入库的资料。

和 `research_service` 的分工：
- `research_service`：检索 → **抓网页正文** → 总结。质量高，但要多抓几次页面；
- 这里：**只用搜索结果自带的标题/链接/摘要**，交给模型润色 + 提取关键信息。

为什么单独做这一条：本机模型（Ollama）场景下，出网最好只出「一次搜索」，
后面的整理全在本机完成。这也正好对上「非 AI 搜索」的定位——检索服务只负责
返回候选，不替我们写答案。

边界（写死在这里，避免上层再想一遍）：
1. 只整理给出的那几行字，不许补新事实——prompt 里已经写死，这里再兜一层：
   模型给出的条目编号必须对得上候选，对不上就丢进 `skipped`，不入库；
2. 一条候选最多整理成一条资料，不合并、不拆分；
3. 整理结果**仍需人确认**才入库（`ui/project_page.py` 里是"看清了再点"的两步）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
from uuid import uuid4

from core.schemas import Project
from services.search_service import SearchHit

MODULE = "search_digest"

# 一次最多整理几条：本机 8B 一次处理太多条会开始"合并"候选，反而失真。
DIGEST_MAX_ITEMS = 6


class SearchDigestError(RuntimeError):
    """整理失败（没候选、模型没给出可用条目）。文案直接给用户看。"""


@dataclass(frozen=True, slots=True)
class DigestItem:
    """一条整理好的资料。`index` 是候选编号（从 1 开始），用来对回链接。"""

    index: int
    title: str
    body: str
    url: str = ""

    def as_source_text(self) -> str:
        """写进 `SourceDocument.content` 的正文：整理后的文字 + 出处。

        出处一定要留着——后面「每条主张要能指回一条资料」全靠它。
        """
        text = self.body.strip()
        if self.url:
            return f"{text}\n\n（出处：{self.url}）"
        return text


@dataclass(frozen=True, slots=True)
class DigestResult:
    items: tuple[DigestItem, ...]
    attempts: int
    # 模型引用了几号候选、但那个编号不存在或重复：不入库，但要报出来。
    skipped: tuple[int, ...] = ()
    note: str = ""


def _hits_block(hits: Sequence[SearchHit], limit: int) -> str:
    lines: list[str] = []
    for i, hit in enumerate(hits[:limit], start=1):
        snippet = " ".join((hit.snippet or "").split())[:300] or "（这条没有摘要）"
        lines.append(f"{i}｜{hit.title or '（无标题）'}｜{hit.url or '（无链接）'}｜{snippet}")
    return "\n".join(lines)


def digest_hits(
    *,
    project: Project,
    hits: Sequence[SearchHit],
    query: str,
    llm,
    limit: int = DIGEST_MAX_ITEMS,
) -> DigestResult:
    """把候选整理成资料。失败抛 `SearchDigestError`，文案可直接展示。"""
    if not hits:
        raise SearchDigestError("先检索出候选，再点整理。")
    if limit <= 0:
        raise SearchDigestError("一次至少整理 1 条。")

    from core.llm_io import SearchDigestOut  # 放函数里：避免 import 时就带上 pydantic 模型树

    block = _hits_block(hits, limit)
    try:
        run = llm.generate_json(
            MODULE,
            out_model=SearchDigestOut,
            project=project,
            sources=(),
            idempotency_key=f"search-digest-{uuid4().hex[:12]}",
            extra={"query": (query or "").strip() or "（未提供关键词）", "hits_block": block},
        )
    except Exception as exc:  # 模型侧任何失败都翻译成一句人话
        raise SearchDigestError(f"整理失败：{type(exc).__name__}。可以再点一次，或直接勾选原文入库。") from exc

    picked = list(hits[:limit])
    items: list[DigestItem] = []
    skipped: list[int] = []
    seen: set[int] = set()
    for raw in run.data.items:
        idx = int(raw.index)
        if idx < 1 or idx > len(picked) or idx in seen:
            skipped.append(idx)
            continue
        seen.add(idx)
        hit = picked[idx - 1]
        items.append(
            DigestItem(
                index=idx,
                title=(raw.title or "").strip() or (hit.title or f"检索结果 {idx}"),
                body=(raw.body or "").strip(),
                url=hit.url or "",
            )
        )

    if not items:
        raise SearchDigestError("模型这次没给出能用的条目。可以再点一次，或直接勾选原文入库。")

    note = ""
    if skipped:
        note = "模型引用了不存在的候选编号：" + "、".join(str(s) for s in sorted(set(skipped))) + "（已忽略）"
    # `generate_json` 直接返回 `LlmResult`（attempts 就在它身上，没有再包一层 .llm）
    attempts = len(getattr(run, "attempts", ()) or ()) or 1
    return DigestResult(items=tuple(items), attempts=attempts, skipped=tuple(sorted(set(skipped))), note=note)
