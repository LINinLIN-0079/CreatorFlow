"""生成入口的三项人工输入：选资料、选策略版本、写自己的想法。

这三项一旦没进提示词，用户就会以为"我选了但没生效"——所以每条都直接断言
发出去的请求体里到底有什么。
"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from config.settings import load_settings
from core.enums import ContentType, LlmMode
from services.content_service import generate_content
from services.errors import ServiceError
from services.llm_client import LLMClient
from tests.factories import make_project, make_source


def _social_json() -> str:
    return json.dumps(
        {
            "title": "秋日琉璃体验课",
            "body": (
                "十月的博山，琉璃工坊里还在烧着炉子。这件演示用文案不是真实调研："
                "它只是把资料里写过的尺寸、时长与价格拎出来，用来说明工作流能跑到哪一步。"
                "想看清楚整个过程，最好自己来一趟。"
            ),
            "structured_sections": {"hashtags": ["#博山琉璃", "#非遗体验"]},
            "claims": [
                {
                    "text": "演示用规格草稿：帆布包主体为 12 安棉帆布",
                    "evidence_text": "演示用规格草稿",
                    "candidate_source_ids": ["S1"],
                    "claim_kind": "factual",
                }
            ],
        },
        ensure_ascii=False,
    )


def _client(settings, captured: list[str]) -> LLMClient:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured.append(payload["messages"][-1]["content"])
        return httpx.Response(
            status_code=200,
            json={
                "choices": [{"message": {"content": _social_json()}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
        )

    return LLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
    )


def _live(settings):
    return replace(settings, llm_mode=LlmMode.live, api_key="sk-test-1234567890abcdef")


def test_只把勾选的资料放进提示词(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1", title="商品规格表", content="12 安棉帆布"))
    repo.add_source(make_source(project.id, "S2", title="价格与售后", content="售价 129 元"))

    captured: list[str] = []
    generate_content(
        project.id,
        ContentType.social_post,
        repo=repo,
        llm=_client(_live(settings), captured),
        source_ids=["S1"],
    )

    prompt = captured[-1]
    assert "12 安棉帆布" in prompt
    assert "售价 129 元" not in prompt, "没勾选的资料不该出现在提示词里"
    assert "共 1 条" in prompt


def test_自己的想法会原样进提示词(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    captured: list[str] = []
    note = "开头先给价格，不要用「宝子们」这种称呼"
    generate_content(
        project.id,
        ContentType.social_post,
        repo=repo,
        llm=_client(_live(settings), captured),
        user_note=note,
    )

    assert note in captured[-1]
    assert "（本次没有额外要求）" not in captured[-1]


def test_没写想法时提示词给出占位而不是空白(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    captured: list[str] = []
    generate_content(
        project.id, ContentType.social_post, repo=repo, llm=_client(_live(settings), captured)
    )

    assert "（本次没有额外要求）" in captured[-1]


def test_指定旧版策略时提示词带的是那一版(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    # mock 策略是确定性的，两版内容一模一样，区分不出来；
    # 所以直接落两版 objective 明显不同的策略，再看指定旧版时进提示词的是哪一版。
    from tests.factories import make_strategy

    repo.add_strategy(make_strategy(project.id, version=1, objective="旧版目标：先讲价格再讲工艺"))
    repo.add_strategy(make_strategy(project.id, version=2, objective="新版目标：先讲非遗故事再讲价格"))
    strategies = repo.list_strategies(project.id)
    first = next(item for item in strategies if item.version == 1)

    captured: list[str] = []
    generate_content(
        project.id,
        ContentType.social_post,
        repo=repo,
        llm=_client(_live(settings), captured),
        strategy_id=first.id,
    )

    prompt = captured[-1]
    assert "旧版目标：先讲价格再讲工艺" in prompt
    assert "新版目标：先讲非遗故事再讲价格" not in prompt, "选了旧版就不该把新版喂进去"


def test_选了不存在的资料会明确报错(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    with pytest.raises(ServiceError, match="已经不在了"):
        generate_content(
            project.id,
            ContentType.social_post,
            repo=repo,
            llm=_client(_live(settings), []),
            source_ids=["S1", "S9"],
        )


def test_一条资料都不选会被拒(repo, settings) -> None:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    with pytest.raises(ServiceError, match="至少要选一条"):
        generate_content(
            project.id,
            ContentType.social_post,
            repo=repo,
            llm=_client(_live(settings), []),
            source_ids=[],
        )


def test_settings_fixture_仍可用() -> None:
    # 防止 conftest 的 fixture 被误删后这些用例静默失效
    assert load_settings(dotenv="").llm_mode

def test_策略导出落盘并留痕(repo, settings, tmp_path) -> None:
    from services.export_service import build_strategy_markdown, export_strategy
    from tests.factories import make_strategy

    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))
    repo.add_strategy(make_strategy(project.id, version=1, objective="做一个能带走的策略导出"))

    doc = build_strategy_markdown(project.id, repo=repo)
    assert doc.markdown.startswith(f"# {project.name} · 传播策略 v1")
    for section in (
        "## 1 传播目标",
        "## 2 受众洞察",
        "## 3 核心信息",
        "## 4 内容支柱",
        "## 5 渠道计划",
        "## 6 执行清单",
        "## 7 还缺什么信息",
        "## 8 说明",
    ):
        assert section in doc.markdown, section
    assert "假设" in doc.markdown, "受众洞察里的假设必须标出来"

    result = export_strategy(project.id, repo=repo, export_dir=tmp_path)
    assert result.path.exists()
    assert result.path.suffix == ".md"
    assert result.record.strategy_version == 1
    assert result.record.export_format.value == "markdown"
    text = result.path.read_text(encoding="utf-8")
    assert "\r\n" not in text
    assert text == doc.markdown

    events = repo.list_events(project.id)
    assert any(
        event.action.value == "exported" and event.target_type.value == "strategy"
        for event in events
    ), "导出策略也要写一条 exported 事件"
    assert repo.list_exports(project.id), "export_record 里要能查到这次导出"


def test_没有策略时导出会明确拒绝(repo, settings, tmp_path) -> None:
    from services.export_service import export_strategy

    project = make_project()
    repo.create_project(project)
    with pytest.raises(ServiceError, match="还没有传播策略"):
        export_strategy(project.id, repo=repo, export_dir=tmp_path)
