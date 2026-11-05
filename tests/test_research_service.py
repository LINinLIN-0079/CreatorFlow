"""AI 查资料：抓正文 + 一轮"拆词→检索→读正文→总结"。全部用 MockTransport + 假 LLM。"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from config.settings import load_settings
from core.ids import new_id, utcnow
from core.llm_io import QueryPlanOut, ResearchBriefOut
from core.schemas import Project
from services.research_service import ResearchError, run_research
from services.search_service import SearchError, fetch_page


def _settings(**over):
    base = load_settings(dotenv="")
    env = {
        "api_key": "sk-test-1234567890",
        "llm_mode": "live",
        "search_provider": "deepseek",
        "search_endpoint": "https://api.example.com/v1/tools/search",
        # 检索必须有独立密钥：S-03 起不再回落到 api_key（见 tests/test_search_service.py）
        "search_api_key": "sk-search-test-only",
        "search_max_results": 5,
    }
    env.update(over)
    return replace(base, **env)


def _project() -> Project:
    now = utcnow()
    return Project(
        id=new_id("project"),
        name="测试项目",
        project_type="cultural_product",
        created_at=now,
        updated_at=now,
    )


class FakeLLM:
    """只实现 run_research 用到的那一个方法。"""

    def __init__(self, *, queries=("淄博 琉璃 价格",), brief=None, fail=()) -> None:
        self.queries = queries
        self.brief = brief or ResearchBriefOut(
            summary="据资料，体验课约 90 分钟，价格 60-120 元。",
            key_points=["时长约 90 分钟", "价格 60-120 元"],
            caveats=["旺季是否涨价没写清"],
            used_ids=["W1"],
        )
        self.fail = set(fail)
        self.calls: list[str] = []

    def generate_json(self, module, *, out_model, **kwargs):
        self.calls.append(module)
        if module in self.fail:
            raise RuntimeError(f"{module} 挂了")
        if module == "research_plan":
            return SimpleNamespace(data=QueryPlanOut(queries=list(self.queries)))
        if module == "research_summary":
            assert "W1" in kwargs["extra"]["web_block"]
            return SimpleNamespace(data=self.brief)
        raise AssertionError(f"没料到的模块 {module}")


def _transport(pages: dict[str, str] | None = None):
    pages = pages or {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/tools/search"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "博山琉璃体验课",
                            "url": "https://a.example/1",
                            "snippet": "一句话摘要",
                            "summary": "长摘要：体验课 90 分钟",
                        },
                        {
                            "title": "重复链接",
                            "url": "https://a.example/1",
                            "snippet": "应当被去重",
                        },
                        {
                            "title": "另一篇",
                            "url": "https://b.example/2",
                            "snippet": "第二篇摘要",
                        },
                    ]
                },
            )
        if path.endswith("/tools/fetch"):
            body = json.loads(request.content.decode("utf-8"))
            url = body["url"]
            if url in pages:
                return httpx.Response(200, json={"title": "抓回来的标题", "content": pages[url]})
            return httpx.Response(500, text="fetch failed")
        return httpx.Response(404, text="not found")

    return httpx.MockTransport(handler)


# ── fetch_page ────────────────────────────────────────────────
def test_抓正文按官方形状取_fetch_端点并解析正文():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"title": "页面标题", "content": "# 正文\n价格 68 元"})

    page = fetch_page(_settings(), "https://a.example/1", transport=httpx.MockTransport(handler))
    assert seen["path"] == "/v1/tools/fetch"  # 由 /v1/tools/search 推出，不写死
    assert seen["body"] == {"url": "https://a.example/1"}
    assert page.title == "页面标题"
    assert "68 元" in page.content


def test_抓正文时_401_说明是密钥问题():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="unauthorized")

    with pytest.raises(SearchError) as exc:
        fetch_page(_settings(), "https://a.example/1", transport=httpx.MockTransport(handler))
    assert "密钥" in exc.value.message_zh


def test_抓正文正文为空时给可操作提示():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"title": "空页面", "content": "   "})

    with pytest.raises(SearchError) as exc:
        fetch_page(_settings(), "https://a.example/1", transport=httpx.MockTransport(handler))
    assert "空" in exc.value.message_zh


# ── run_research ──────────────────────────────────────────────
def test_一轮研究_拆词去重抓正文并总结出处():
    llm = FakeLLM()
    result = run_research(
        _settings(),
        llm,
        project=_project(),
        question="博山琉璃体验课多少钱",
        transport=_transport({"https://a.example/1": "正文：90 分钟，60-120 元。", "https://b.example/2": "正文：需预约。"}),
    )
    assert llm.calls == ["research_plan", "research_summary"]
    assert result.queries == ("淄博 琉璃 价格",)
    assert [doc.url for doc in result.docs] == ["https://a.example/1", "https://b.example/2"]
    assert all(doc.fetched for doc in result.docs)
    assert result.brief.summary.startswith("据资料")
    text = result.as_source_text()
    assert "[W1]" in text and "https://a.example/1" in text
    assert "未逐条人工核实" in text
    assert "仍需核实" in text


def test_未开检索时先提示去开():
    settings = load_settings(dotenv="")  # 默认 provider=none
    with pytest.raises(ResearchError) as exc:
        run_research(settings, FakeLLM(), project=_project(), question="随便查点")
    assert "模型连接" in exc.value.message_zh


def test_问题为空时不去联网():
    with pytest.raises(ResearchError) as exc:
        run_research(_settings(), FakeLLM(), project=_project(), question="   ", transport=_transport())
    assert "要查什么" in exc.value.message_zh


def test_抓不到正文时退回检索摘要并标注():
    llm = FakeLLM()
    result = run_research(
        _settings(),
        llm,
        project=_project(),
        question="博山琉璃体验课多少钱",
        transport=_transport({}),  # 所有 fetch 都 500
    )
    assert result.docs and all(not doc.fetched for doc in result.docs)
    assert "长摘要" in result.docs[0].content  # 退回到 summary
    assert result.docs[0].note  # 保留失败原因给界面显示


def test_模型总结失败时退回检索摘要并坦白():
    llm = FakeLLM(fail=("research_summary",))
    result = run_research(
        _settings(),
        llm,
        project=_project(),
        question="博山琉璃体验课多少钱",
        transport=_transport({"https://a.example/1": "正文：90 分钟。"}),
    )
    assert "模型总结失败" in result.note
    assert result.brief.caveats and "没有经过模型整理" in result.brief.caveats[0]


def test_拆词失败时用原问题检索():
    llm = FakeLLM(fail=("research_plan",))
    result = run_research(
        _settings(),
        llm,
        project=_project(),
        question="博山琉璃体验课多少钱",
        transport=_transport({"https://a.example/1": "正文：90 分钟。"}),
    )
    assert result.queries == ("博山琉璃体验课多少钱",)
    assert "拆检索词失败" in result.note


def test_检索没有结果时给换词建议():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []})

    with pytest.raises(ResearchError) as exc:
        run_research(
            _settings(),
            FakeLLM(),
            project=_project(),
            question="非常冷门的词",
            transport=httpx.MockTransport(handler),
        )
    assert "换个说法" in exc.value.message_zh


def test_tavily抓正文走_extract且能报告截断(monkeypatch):
    """F-21：Tavily 没有 /fetch（404），且 truncated 不能永远 False。"""
    import os

    import httpx

    from config.settings import load_settings

    for name in ("CREATORFLOW_SEARCH_PROVIDER", "CREATORFLOW_SEARCH_API_KEY", "CREATORFLOW_SEARCH_ENDPOINT"):
        os.environ.pop(name, None)
    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("CREATORFLOW_SEARCH_API_KEY", "tvly-test-key-123456")
    settings = load_settings(dotenv="")

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={"results": [{"url": "https://a.example/1", "raw_content": "正文" * 12000}]},
        )

    page = fetch_page(settings, "https://a.example/1", transport=httpx.MockTransport(handler))

    assert seen["path"] == "/extract"
    assert "https://a.example/1" in seen["body"]
    assert len(page.content) == 20000
    assert page.truncated is True
