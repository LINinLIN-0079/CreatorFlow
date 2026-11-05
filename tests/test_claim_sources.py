"""挂来源轮：只填候选、只认真实编号、不碰审核状态。"""

from __future__ import annotations

from types import SimpleNamespace

from core.enums import ClaimKind
from core.llm_io import ClaimMappingOut, ClaimOut, ClaimSourceMapOut, ContentOut
from services import claim_source_service
from tests.factories import make_project, make_source


class FakeLLM:
    def __init__(self, mappings=()) -> None:
        self.mappings = list(mappings)
        self.calls: list[tuple[str, str]] = []

    def generate_json(self, module, *, out_model, **kwargs):
        self.calls.append((module, kwargs["extra"]["claims_block"]))
        return SimpleNamespace(
            data=ClaimSourceMapOut(mappings=self.mappings),
            attempts=["claim_sources 第 1 次"],
        )


def _claims() -> list[ClaimOut]:
    return [
        ClaimOut(text="试点门店只有 3 家", claim_kind=ClaimKind.factual),
        ClaimOut(text="缺货率从 6.1% 降到 3.4%", claim_kind=ClaimKind.factual),
        ClaimOut(text="全国 1200 家门店已上线", claim_kind=ClaimKind.factual),
        ClaimOut(text="客户未提供全年数据", claim_kind=ClaimKind.missing_info),
    ]


def test_只认项目里真实存在的编号_且不挂缺料项() -> None:
    project = make_project()
    sources = [make_source(project.id, "S1"), make_source(project.id, "S2")]
    claims = _claims()
    llm = FakeLLM(
        [
            ClaimMappingOut(claim_seq=1, source_ids=["S1", "S9"]),
            ClaimMappingOut(claim_seq=2, source_ids=["S2"]),
            ClaimMappingOut(claim_seq=3, source_ids=[]),
            ClaimMappingOut(claim_seq=4, source_ids=["S1"]),
            ClaimMappingOut(claim_seq=5, source_ids=["S1"]),
        ]
    )

    summary = claim_source_service.fill_candidate_ids(
        project=project, sources=sources, claims=claims, llm=llm
    )

    assert summary.claims_seen == 4
    assert summary.claims_attached == 2
    assert summary.attempts == 1
    got = summary.claims
    assert [c.candidate_source_ids for c in got] == [["S1"], ["S2"], [], []]
    # 原对象不动（frozen）：S9 不存在被丢掉，missing_info 不挂来源
    assert [c.candidate_source_ids for c in claims] == [[], [], [], []]
    # 丢掉的编号要报出来（F-08），不能静默消失
    assert summary.skipped_ids == ("S9",)


def test_模型给出的候选来源里混入不存在的编号会被报出来() -> None:
    project = make_project()
    sources = [make_source(project.id, f"S{n}") for n in range(1, 6)]
    llm = FakeLLM(
        [ClaimMappingOut(claim_seq=1, source_ids=[f"S{n}" for n in range(1, 6)] + ["S404"])]
    )

    summary = claim_source_service.fill_candidate_ids(
        project=project, sources=sources, claims=[ClaimOut(text="门店已经开到 1200 家")], llm=llm
    )

    assert summary.claims[0].candidate_source_ids == [f"S{n}" for n in range(1, 6)]
    assert summary.skipped_ids == ("S404",)


def test_主张按序号给模型_不让它改写字句() -> None:
    project = make_project()
    sources = [make_source(project.id, "S1")]
    claims = _claims()
    llm = FakeLLM([])

    claim_source_service.fill_candidate_ids(
        project=project, sources=sources, claims=claims, llm=llm
    )

    module, block = llm.calls[0]
    assert module == "claim_sources"
    assert block.splitlines()[0] == "1. 试点门店只有 3 家"
    assert block.splitlines()[2] == "3. 全国 1200 家门店已上线"


def test_没有资料时一次模型都不调() -> None:
    project = make_project()
    claims = _claims()
    llm = FakeLLM([])

    summary = claim_source_service.fill_candidate_ids(
        project=project, sources=[], claims=claims, llm=llm
    )

    assert summary.claims_attached == 0
    assert summary.attempts == 0
    assert llm.calls == []


def test_挂来源轮走_claim_check_阶段_且提示词能渲染() -> None:
    from core.prompts import DEFAULT_REGISTRY
    from services.llm_client import _STAGE_BY_MODULE

    assert _STAGE_BY_MODULE["claim_sources"].name == "claim_check"
    spec = DEFAULT_REGISTRY.spec("claim_sources")
    assert "$claims_block" in spec.user
    assert "claim_sources_v1" == spec.version

class _TwoStepLlm:
    """第一步给一份“没有来源”的稿子，第二步（claim_sources）给 S1。

    这是真正要证明的链路：挂来源轮填的候选，必须被 core/validation 认成有效来源，
    否则 UI 上永远只有「无有效来源」，演示脚本里那句“来源 S1”就是假的。
    """

    def __init__(self, settings) -> None:
        self.settings = settings
        self.calls: list[str] = []

    def generate_json(self, module, *, out_model, project, sources, idempotency_key, **kwargs):
        self.calls.append(module)
        if module == "claim_sources":
            return SimpleNamespace(
                data=ClaimSourceMapOut(
                    mappings=[ClaimMappingOut(claim_seq=1, source_ids=["S1"])]
                ),
                attempts=("claim_sources 第 1 次",),
            )
        from services.llm_client import LlmAttempt, LlmResult

        data = ContentOut(
            title="测试稿",
            body=(
                "古镇夜游从 19 点开始，现场还有非遗市集。\n"
                "门票与预约方式见景区公告，活动如遇雨天顺延一天；\n"
                "自驾建议停南门外停车场，步行约 5 分钟到场；\n"
                "想去的记得提前在小程序上选日期，当日不设现场售票。"
            ),
            structured_sections={"hashtags": ["#夜游", "#非遗"]},
            claims=[ClaimOut(text="夜游 19 点开始")],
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


def _seeded(repo):
    from tests.factories import make_source

    project = repo.create_project(make_project())
    for n in (1, 2, 3):
        repo.add_source(make_source(project.id, source_id=f"S{n}"))
    return project


def test_挂来源轮真的把支持率提上去(repo, settings) -> None:
    import dataclasses

    from services import content_service

    project = _seeded(repo)
    llm = _TwoStepLlm(dataclasses.replace(settings, attach_sources=True))

    run = content_service.generate_content(
        project.id, content_service.ContentType.social_post, repo=repo, llm=llm
    )

    assert "claim_sources" in llm.calls
    assert run.stats.fact_claims == 1
    assert run.stats.with_valid_source == 1, "挂上的 S1 必须被算成有效来源"
    claims = repo.claims_for_content(run.content.id)
    assert claims[0].validated_source_ids == ["S1"]


def test_关掉开关时不跑挂来源轮(repo, settings) -> None:
    import dataclasses

    from services import content_service

    project = _seeded(repo)
    llm = _TwoStepLlm(dataclasses.replace(settings, attach_sources=False))

    run = content_service.generate_content(
        project.id, content_service.ContentType.social_post, repo=repo, llm=llm
    )

    assert "claim_sources" not in llm.calls
    assert run.stats.with_valid_source == 0
