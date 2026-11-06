"""向量通道的纯逻辑测试：不发网络请求。"""

from __future__ import annotations

import pytest

from services import embedding_service as es


def test_pack_unpack_roundtrip():
    vec = [0.5, -1.25, 3.0]
    blob = es.pack(vec)
    assert isinstance(blob, bytes)
    assert es.unpack(blob) == pytest.approx(vec)
    assert es.unpack(None) == []
    assert es.unpack(b"") == []


def test_cosine_basics():
    assert es.cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert es.cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert es.cosine([1, 0], [-1, 0]) == pytest.approx(-1.0)
    assert es.cosine([], [1]) == 0.0
    assert es.cosine([1, 2], [1, 2, 3]) == 0.0  # 维度不一致时宁可不比


def test_embed_texts_needs_key():
    with pytest.raises(es.EmbeddingError, match="密钥"):
        es.embed_texts(["一句话"], api_key="  ")


def test_embed_texts_empty_input_is_noop():
    assert es.embed_texts([], api_key="sk-test") == []
    assert es.embed_texts(["   ", ""], api_key="sk-test") == []


def test_candidate_pairs_respects_top_k_and_threshold():
    ids = ["a", "b", "c", "d"]
    vectors = [
        [1.0, 0.0],
        [0.99, 0.14],
        [0.0, 1.0],
        [-1.0, 0.0],
    ]
    pairs = es.candidate_pairs(ids, vectors, top_k=1, min_score=0.5, limit=10)
    assert pairs, "至少要挑出 a-b 这一对"
    assert (0, 1) in [(i, j) for i, j, _ in pairs]
    # 每个点最多 top_k 次
    degree: dict[int, int] = {}
    for i, j, _ in pairs:
        degree[i] = degree.get(i, 0) + 1
        degree[j] = degree.get(j, 0) + 1
    assert max(degree.values()) <= 2


def test_candidate_pairs_handles_bad_input():
    assert es.candidate_pairs(["a"], [[1.0]]) == []
    assert es.candidate_pairs([], []) == []
    assert es.candidate_pairs(["a", "b"], [[1.0]]) == []  # 长度不匹配直接不猜


def test_rank_by_query_sorts_and_filters():
    vectors = [[1.0, 0.0], [0.9, 0.1], [0.0, 1.0]]
    ranked = es.rank_by_query(vectors, [1.0, 0.0], min_score=0.5)
    assert [index for index, _ in ranked] == [0, 1]
    assert es.rank_by_query(vectors, []) == []
