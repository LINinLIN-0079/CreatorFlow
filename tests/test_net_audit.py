"""出网审计与「完全本机」守卫的回归。

这两件事是「数据不出本机」这句话的唯一凭据，所以断言要卡在行为上：
真的发请求就会被记一笔，真的往外发就会被打断，本机地址不会被误记成出网。
"""

from __future__ import annotations

import pytest

from services import net_audit


@pytest.fixture(autouse=True)
def _clean():
    net_audit.reset()
    net_audit.set_guard(False)
    yield
    net_audit.reset()
    net_audit.set_guard(False)


def test_本机地址不算出网():
    net_audit.record("llm", "http://127.0.0.1:11434/v1/chat/completions", note="qwen3-8b-local")
    summary = net_audit.summary()
    assert (summary.total, summary.outbound, summary.local) == (1, 0, 1)
    assert summary.zero_outbound is True


def test_云端地址记账为出网():
    net_audit.record("llm", "https://api.deepseek.com/v1/chat/completions", note="deepseek-chat")
    net_audit.record("search", "https://api.tavily.com/search", note="tavily")
    summary = net_audit.summary()
    assert (summary.total, summary.outbound, summary.local) == (2, 2, 0)
    assert summary.zero_outbound is False
    assert summary.hosts == (("api.deepseek.com", 1), ("api.tavily.com", 1))


def test_同名域名合并计数():
    for _ in range(3):
        net_audit.record("llm", "https://api.deepseek.com/v1/chat/completions")
    assert net_audit.summary().hosts == (("api.deepseek.com", 3),)


def test_守卫拦下出网请求并计数():
    net_audit.set_guard(True)
    with pytest.raises(net_audit.GuardTripped) as excinfo:
        net_audit.check("https://api.deepseek.com/v1/chat/completions", "模型")
    assert "api.deepseek.com" in str(excinfo.value)
    assert "不会替你偷偷放行" in str(excinfo.value)
    summary = net_audit.summary()
    assert summary.blocked == 1
    assert summary.total == 0  # 被拦下的不算「发出去了」


def test_守卫放行本机请求():
    net_audit.set_guard(True)
    net_audit.check("http://127.0.0.1:11434/v1/chat/completions", "模型")
    assert net_audit.summary().blocked == 0


def test_守卫关掉后不再拦():
    net_audit.set_guard(True)
    net_audit.set_guard(False)
    net_audit.check("https://api.tavily.com/search", "检索")
    assert net_audit.summary().blocked == 0


def test_清零重记不动守卫():
    net_audit.set_guard(True)
    net_audit.record("llm", "https://api.deepseek.com/v1/chat/completions")
    net_audit.clear()
    assert net_audit.summary().total == 0
    assert net_audit.guard_enabled() is True


def test_取不出域名时如实显示原样():
    net_audit.record("other", "不是地址")
    assert net_audit.summary().hosts[0][0] == "不是地址"
