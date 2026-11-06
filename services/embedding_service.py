"""向量（embedding）通道：把一句句说法变成向量，用于召回与语义检索。

只做两件事：把文本送去 /v1/embeddings 拿回向量、把向量和余弦相似度算清楚。
关系判断仍然交给 LLM —— 向量只回答"谁离谁近"，不回答"是什么关系、为什么"。

密钥与地址**只从调用方传入的会话态**取，本模块不读环境、不落盘；
每一次出网都先过 `net_audit.check()`，所以「完全本机」开关仍然管得住它。
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from array import array
from typing import Sequence

from services import net_audit

DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_MODEL = "BAAI/bge-m3"
DEFAULT_TIMEOUT = 30.0
# 一次最多送多少条：太多了单次响应会慢，也不利于出错时定位。
BATCH = 32


class EmbeddingError(Exception):
    """向量服务出错时的中文提示。"""


def pack(vector: Sequence[float]) -> bytes:
    """float32 紧凑存进 SQLite（BLOB），比 JSON 省一半以上。"""
    return array("f", [float(x) for x in vector]).tobytes()


def unpack(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    buf = array("f")
    buf.frombytes(bytes(blob))
    return list(buf)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def embed_texts(
    texts: Sequence[str],
    *,
    api_key: str,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[list[float]]:
    """把若干段文本换成向量。失败一律抛 `EmbeddingError`（中文），由界面决定怎么兜。"""
    items = [text.strip() for text in texts if text and text.strip()]
    if not items:
        return []
    if not api_key.strip():
        raise EmbeddingError("还没填向量模型的密钥——语义检索用不了，先按关键词找。")

    url = f"{base_url.rstrip('/')}/embeddings"
    net_audit.check(url, "向量")

    vectors: list[list[float]] = []
    for start in range(0, len(items), BATCH):
        chunk = items[start : start + BATCH]
        payload = json.dumps(
            {"model": model, "input": chunk, "encoding_format": "float"},
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key.strip()}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "ignore")[:200]
            except Exception:  # 读响应体失败不该盖掉原始错误
                detail = ""
            raise EmbeddingError(
                f"向量服务返回 {exc.code}（{detail or '没有说明'}）。"
                "检查模型名、密钥额度，或把地址换成你的服务地址。"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EmbeddingError(f"向量服务连不上（{exc}）。可以先用关键词找。") from exc

        net_audit.record("向量", url)
        rows = body.get("data") or []
        if len(rows) != len(chunk):
            raise EmbeddingError("向量服务返回的条数和发过去的不一致，先别用这次结果。")
        for row in sorted(rows, key=lambda r: int(r.get("index", 0))):
            vectors.append([float(x) for x in (row.get("embedding") or [])])
    return vectors


def candidate_pairs(
    node_ids: Sequence[str],
    vectors: Sequence[Sequence[float]],
    *,
    top_k: int = 4,
    min_score: float = 0.55,
    limit: int = 40,
) -> list[tuple[int, int, float]]:
    """按余弦相似度取候选对：每个点只取最近的 top_k 个，避免 n² 全塞给模型。"""
    if len(node_ids) != len(vectors) or len(node_ids) < 2:
        return []
    scored: list[tuple[float, int, int]] = []
    for i in range(len(node_ids)):
        for j in range(i + 1, len(node_ids)):
            score = cosine(vectors[i], vectors[j])
            if score < min_score:
                continue
            scored.append((score, i, j))
    scored.sort(reverse=True)

    per_node: dict[int, int] = {}
    picked: list[tuple[int, int, float]] = []
    for score, i, j in scored:
        if len(picked) >= limit:
            break
        if per_node.get(i, 0) >= top_k or per_node.get(j, 0) >= top_k:
            continue
        per_node[i] = per_node.get(i, 0) + 1
        per_node[j] = per_node.get(j, 0) + 1
        picked.append((i, j, score))
    return picked


def rank_by_query(
    vectors: Sequence[Sequence[float]],
    query_vector: Sequence[float],
    *,
    min_score: float = 0.3,
) -> list[tuple[int, float]]:
    """把查询向量和每条节点向量比一遍，返回 (下标, 分数) 并按分数降序。"""
    if not query_vector:
        return []
    ranked = [(index, cosine(vector, query_vector)) for index, vector in enumerate(vectors)]
    ranked = [(index, score) for index, score in ranked if score >= min_score]
    ranked.sort(key=lambda item: item[1], reverse=True)
    return ranked
