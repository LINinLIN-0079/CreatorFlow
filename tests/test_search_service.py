"""联网检索：三种服务形状、结果解析、错误翻译。全部用 MockTransport。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from config.settings import load_settings
from services.search_service import SearchError, search_web


def _settings(**over):
    base = load_settings(dotenv="")
    env = {
        "api_key": "sk-test-1234567890",
        "llm_mode": "live",
        "search_provider": "deepseek",
        "search_endpoint": "https://api.example.com/v1/tools/search",
        "search_api_key": "",
        "search_max_results": 5,
    }
    env.update(over)
    return replace(base, **env)


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_默认关闭时给出开启指引():
    settings = load_settings(dotenv="")
    assert settings.search_enabled is False
    with pytest.raises(SearchError) as exc:
        search_web(settings, "淄博 琉璃")
    assert "模型连接" in exc.value.message_zh


def test_deepseek_形状用_bearer_并解析_results():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = __import__("json").loads(request.content.decode("utf-8"))
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "淄博琉璃体验课", "url": "https://a.example/1", "content": "价格 68 元"},
                    {"title": "无摘要条目", "link": "https://a.example/2"},
                ]
            },
        )

    out = search_web(_settings(), "琉璃 体验课", transport=_transport(handler))
    assert seen["auth"] == "Bearer sk-test-1234567890"
    assert seen["body"] == {"query": "琉璃 体验课", "count": 5, "need_content": False}
    assert [h.title for h in out.hits] == ["淄博琉璃体验课", "无摘要条目"]
    assert out.hits[1].url == "https://a.example/2"
    assert "价格 68 元" in out.hits[0].as_source_text()
    assert "https://a.example/1" in out.hits[0].as_source_text()


def test_tavily_形状把_key_放_body():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = __import__("json").loads(request.content.decode("utf-8"))
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": [{"title": "t", "url": "u", "content": "c"}]})

    settings = _settings(
        search_provider="tavily", search_endpoint="https://api.tavily.com/search"
    )
    search_web(settings, "query", transport=_transport(handler))
    assert seen["body"]["api_key"] == "sk-test-1234567890"
    assert seen["auth"] is None


def test_解析不了的结构返回空并给出说明():
    transport = _transport(lambda request: httpx.Response(200, json={"weird": 1}))
    out = search_web(_settings(), "q", transport=transport)
    assert out.hits == ()
    assert "没有解析出结果" in out.note


def test_结果条数受_max_results_限制():
    many = [{"title": f"t{i}", "url": f"u{i}"} for i in range(10)]
    transport = _transport(lambda request: httpx.Response(200, json={"results": many}))
    out = search_web(_settings(search_max_results=3), "q", transport=transport)
    assert len(out.hits) == 3


def test_401_说明密钥被拒():
    transport = _transport(lambda request: httpx.Response(401, json={"error": "no"}))
    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "q", transport=transport)
    assert "密钥" in exc.value.message_zh


def test_404_指出端点写错():
    transport = _transport(lambda request: httpx.Response(404))
    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "q", transport=transport)
    assert "端点不存在" in exc.value.message_zh


def test_返回不是_json_时提示可能填成了网页地址():
    transport = _transport(lambda request: httpx.Response(200, text="<html>hi</html>"))
    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "q", transport=transport)
    assert "不是 JSON" in exc.value.message_zh


def test_空关键词直接拒绝():
    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "   ")
    assert "关键词" in exc.value.message_zh


def test_网络异常翻译成中文():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "q", transport=_transport(boom))
    assert "无法连接" in exc.value.message_zh


def test_超时被识别():
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(SearchError) as exc:
        search_web(_settings(), "q", transport=_transport(slow))
    assert "超时" in exc.value.message_zh


def test_自定义端点也走同一形状():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [{"name": "n", "href": "h", "snippet": "s"}]})

    settings = _settings(search_provider="custom", search_endpoint="https://gw.local/search")
    out = search_web(settings, "q", transport=_transport(handler))
    assert seen["url"] == "https://gw.local/search"
    assert out.hits[0].title == "n"
    assert out.hits[0].url == "h"
    assert "s" in out.hits[0].as_source_text()


def test_没密钥时给的是缺密钥而不是协议错误(monkeypatch) -> None:
    """空密钥会拼出 "Authorization: Bearer "（尾空格），h11 判非法头抛 LocalProtocolError。

    界面只显示一句 LocalProtocolError，人根本猜不到是"没填密钥"。这里要求提前拦掉。
    """
    from config.settings import load_settings

    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setenv("CREATORFLOW_LLM_API_KEY", "")
    settings = load_settings(dotenv="")

    with pytest.raises(SearchError) as err:
        search_web(settings, "淄博 琉璃")
    assert "需要密钥" in err.value.message_zh


def test_密钥混入非ASCII时提示重新填(monkeypatch) -> None:
    """粘贴了带中文的内容进密钥框：HTTP 头不合法，必须说清原因。"""
    from config.settings import load_settings

    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setenv("CREATORFLOW_LLM_API_KEY", "sk-abc淄博琉璃")
    settings = load_settings(dotenv="")

    with pytest.raises(SearchError) as err:
        search_web(settings, "淄博 琉璃")
    assert "非 ASCII" in err.value.message_zh


def test_官方_search_返回形状的_summary_会被当作摘要():
    """官方 docs：/v1/tools/search 返回 results[]，每条有 snippet 与 summary。

    summary 是给模型读的长摘要（600~800 字），snippet 只给 UI 看；
    入库正文要用 summary，否则存进去只有一句话。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "rerank_score": 2.1,
                        "title": "淄博琉璃体验课攻略",
                        "url": "https://b.example/1",
                        "snippet": "一句话摘要",
                        "summary": "长摘要：博山琉璃体验课通常 90 分钟，价格 60–120 元。",
                        "content": "",
                        "site_name": "b.example",
                        "authority": 3,
                    }
                ]
            },
        )

    out = search_web(_settings(), "淄博 琉璃 体验课", transport=_transport(handler))
    assert len(out.hits) == 1
    assert out.hits[0].title == "淄博琉璃体验课攻略"
    assert "90 分钟" in out.hits[0].as_source_text()
    assert "https://b.example/1" in out.hits[0].as_source_text()
