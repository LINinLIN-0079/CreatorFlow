"""生成服务（02 的 SVC 组）：把流水线接上数据库。

这里验证的是"一次真实点击会发生什么"：写了几行 prompt_run、策略/内容版本怎么涨、
失败时数据库里留下什么、以及 UI 拿到的是不是一句人话错误。
"""

from __future__ import annotations

import dataclasses

import httpx
import pytest

from core.enums import IssueCode, LlmErrorClass, LlmMode, ProjectType, ReviewStatus
from core.llm_io import ClaimOut, ContentOut
from storage import database
from services import content_service, strategy_service
from services.llm_client import LlmAttempt, LlmResult, LLMClient
from tests.factories import make_project, make_source

PROJECT_TYPE = ProjectType.cultural_product


@pytest.fixture()
def seeded(repo):
    project = repo.create_project(make_project(project_type=PROJECT_TYPE))
    for n in (1, 2, 3):
        repo.add_source(make_source(project.id, source_id=f"S{n}"))
    return project


def _mock_client(settings) -> LLMClient:
    return LLMClient(settings)


def _count_prompt_runs(db_path) -> int:
    with database.read_conn(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM prompt_run").fetchone()[0]


def test_svc01_strategy_run_writes_draft_prompt_run_and_event(seeded, repo, settings, db_path) -> None:
    run = strategy_service.generate_strategy(seeded.id, repo=repo, llm=_mock_client(settings))
    assert run.strategy.version == 1
    assert run.strategy.project_id == seeded.id
    assert run.strategy.prompt_run_id == run.prompt_runs[-1].id
    assert repo.latest_strategy(seeded.id).id == run.strategy.id
    assert _count_prompt_runs(db_path) == 1
    event = repo.list_events(seeded.id)[0]
    assert event.action.value == "generated"
    assert event.target_id == run.strategy.id
    assert event.actor_type.value == "ai"


def test_svc02_strategy_version_increments(seeded, repo, settings) -> None:
    client = _mock_client(settings)
    first = strategy_service.generate_strategy(seeded.id, repo=repo, llm=client)
    second = strategy_service.generate_strategy(seeded.id, repo=repo, llm=client)
    assert (first.strategy.version, second.strategy.version) == (1, 2)
    assert [s.version for s in repo.list_strategies(seeded.id)] == [2, 1]


def test_svc03_missing_sources_fails_fast_without_calling_model(repo, settings, db_path) -> None:
    project = repo.create_project(make_project())
    with pytest.raises(strategy_service.ServiceError) as excinfo:
        strategy_service.generate_strategy(project.id, repo=repo, llm=_mock_client(settings))
    assert "资料" in excinfo.value.message_zh
    assert _count_prompt_runs(db_path) == 0, "前置条件不满足时不该产生任何模型调用记录"


def test_svc04_social_post_run_persists_content_claims_and_links(seeded, repo, settings) -> None:
    run = content_service.generate_content(
        seeded.id, content_service.ContentType.social_post, repo=repo, llm=_mock_client(settings)
    )
    stored = repo.claims_for_content(run.content.id)
    assert [c.id for c in stored] == [c.id for c in run.claims]
    assert all(c.review_status is ReviewStatus.needs_review for c in stored)
    assert all(c.candidate_source_ids for c in stored)
    assert run.stats.pending == len(stored)
    assert repo.list_events(seeded.id)[0].target_type.value == "content"


def test_svc05_video_run_has_shots_and_version_two_on_repeat(seeded, repo, settings) -> None:
    client = _mock_client(settings)
    first = content_service.generate_content(
        seeded.id, content_service.ContentType.short_video_script, repo=repo, llm=client
    )
    second = content_service.generate_content(
        seeded.id, content_service.ContentType.short_video_script, repo=repo, llm=client
    )
    assert first.content.structured_sections["shots"]
    assert (first.content.version, second.content.version) == (1, 2)
    assert repo.next_content_version(seeded.id, content_service.ContentType.short_video_script) == 3


def test_svc06_content_links_to_latest_strategy(seeded, repo, settings) -> None:
    strategy = strategy_service.generate_strategy(seeded.id, repo=repo, llm=_mock_client(settings))
    run = content_service.generate_content(
        seeded.id, content_service.ContentType.social_post, repo=repo, llm=_mock_client(settings)
    )
    assert run.content.strategy_id == strategy.strategy.id


def test_svc07_model_failure_is_persisted_then_surfaced_as_service_error(
    seeded, repo, settings, db_path, tmp_path
) -> None:
    live = dataclasses.replace(
        settings, llm_mode=LlmMode.live, api_key="sk-test-abcdefgh", log_dir=tmp_path / "logs"
    )
    client = LLMClient(
        live,
        transport=httpx.MockTransport(lambda request: httpx.Response(401, json={"error": "bad key"})),
        sleep=lambda _s: None,
    )
    with pytest.raises(strategy_service.ServiceError) as excinfo:
        strategy_service.generate_strategy(seeded.id, repo=repo, llm=client)
    assert excinfo.value.error_class is LlmErrorClass.AUTH
    assert repo.latest_strategy(seeded.id) is None, "失败不该留下半成品策略"
    with database.read_conn(db_path) as conn:
        rows = conn.execute("SELECT status, error_class FROM prompt_run").fetchall()
    assert rows and rows[0]["status"] == "failed"
    assert rows[0]["error_class"] == "AUTH"


class _StubLlm:
    """替身：直接给一份"来源写错"的模型输出，验证服务层是否把它落成 issue。"""

    def __init__(self, content_type) -> None:
        self.content_type = content_type

    def generate_json(self, module, *, out_model, project, sources, idempotency_key, **kwargs):
        data = ContentOut(
            title="测试",
            body=(
                "古镇夜游从 19 点开始，现场还有非遗市集。\n"
                "门票与预约方式见景区公告，活动如遇雨天顺延一天；\n"
                "自驾建议停南门外停车场，步行约 5 分钟到场；\n"
                "想去的记得提前在小程序上选日期，当日不设现场售票。"
            ),
            structured_sections={"hashtags": ["#夜游", "#非遗"]},
            claims=[ClaimOut(text="夜游 19 点开始", candidate_source_ids=["S9"])],
        )
        return LlmResult(
            module=module,
            stage=__import__("core.enums", fromlist=["Stage"]).Stage.content,
            prompt_version="social_post_v1",
            prompt_sha256="a" * 64,
            model_name="stub",
            mode="mock",
            request_hash="b" * 16,
            idempotency_key=idempotency_key,
            text="{}",
            data=data,
            attempts=(LlmAttempt(number=1, status="ok", error_class=None, latency_ms=3),),
            elapsed_ms=3,
        )


def test_svc08_invalid_source_from_model_lands_as_issue_row(seeded, repo) -> None:
    run = content_service.generate_content(
        seeded.id,
        content_service.ContentType.social_post,
        repo=repo,
        llm=_StubLlm(content_service.ContentType.social_post),
    )
    issues = repo.list_issues(run.content.id)
    codes = {issue.code for issue in issues}
    assert IssueCode.source_id_not_found in codes
    assert IssueCode.claim_without_source in codes
    assert repo.pending_claims(seeded.id, content_service.ContentType.social_post, 1)


def test_svc09_repo_reports_nothing_to_export_before_generation(seeded, repo) -> None:
    assert repo.pending_counts(seeded.id) == {}
    assert repo.latest_strategy(seeded.id) is None
