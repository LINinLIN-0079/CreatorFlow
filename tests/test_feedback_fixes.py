"""用户第三轮反馈（资料可查看/编辑、策略选用资料、视频文案）的回归用例。

三条对应关系：
1. ① 页"只能看到资料标题" → `Repository.update_source()` + 详情面板；
   改正文必须把这条资料的"已验证"关联清掉，否则旧句子会继续挂着过期来源。
2. ② 页"无法选择用哪些资料" → `generate_strategy(source_ids=...)`。
3. ③ 页"还要有配套视频文案" → `ContentType.video_copy`（独立版本、独立审核）。
"""

from __future__ import annotations

import pytest

from core.enums import ContentType, ReviewStatus
from core.schemas import ContentDraft
from core.ids import new_id, utcnow
from services import content_service, export_service, strategy_service
from services.errors import ServiceError
from services.llm_client import LLMClient
from tests.factories import make_claim, make_content, make_project, make_source


def _seed(repo, *, sources: int = 2):
    project = repo.create_project(make_project())
    texts = ["帆布包主体为 12 安棉帆布，尺寸 38x34x10cm", "纹样取自潍县风筝的沙燕造型"]
    for index in range(sources):
        repo.add_source(
            make_source(
                project.id,
                source_id=f"S{index + 1}",
                title=f"资料 {index + 1}",
                content=texts[index % len(texts)],
            )
        )
    return project


def _link_validated(repo, project_id: str, claim_id: str, source_id: str) -> None:
    from core.schemas import ClaimSource

    repo.add_claim_source(
        ClaimSource(
            claim_id=claim_id,
            project_id=project_id,
            source_id=source_id,
            link_status="validated",
            created_at=utcnow(),
        )
    )


# ── ① 资料可查看/编辑 ───────────────────────────────────────────────────
def test_改资料正文会清空这条资料的已验证关联(repo):
    project = _seed(repo)
    draft = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(draft.id, 1, text="帆布包 38x34x10cm"))
    _link_validated(repo, project.id, claim.id, "S1")
    assert repo.get_claim(claim.id).validated_source_ids == ["S1"]

    updated = repo.update_source(
        project.id, "S1", content="改过的正文：尺寸改成了 40x36cm"
    )

    assert updated is not None
    assert "40x36cm" in updated.content
    # 正文变了，旧关联不再成立 → 这条资料不再给任何主张"背书"
    assert repo.get_claim(claim.id).validated_source_ids == []


def test_只改标题不动关联(repo):
    project = _seed(repo)
    draft = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(draft.id, 1, text="帆布包 38x34x10cm"))
    _link_validated(repo, project.id, claim.id, "S1")

    repo.update_source(project.id, "S1", title="新标题：商品规格表")

    assert repo.get_source(project.id, "S1").title == "新标题：商品规格表"
    assert repo.get_claim(claim.id).validated_source_ids == ["S1"]


def test_改不存在的资料返回None(repo):
    project = _seed(repo)
    assert repo.update_source(project.id, "S9", content="随便") is None


# ── ② 策略只用选中的资料 ────────────────────────────────────────────────
def test_策略只把选中的资料喂给模型(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)
    repo.add_source(make_source(project.id, source_id="S3", title="资料 3", content="只在第三条资料里出现的细节：199 元"))

    run = strategy_service.generate_strategy(
        project.id, repo=repo, llm=llm, source_ids=["S3"]
    )

    joined = " ".join(item.text for item in run.strategy.key_messages)
    assert "199 元" in joined or "只在第三条资料" in joined
    assert "38x34x10cm" not in joined


def test_传给策略的资料不存在时给中文错误(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)
    with pytest.raises(ServiceError) as caught:
        strategy_service.generate_strategy(
            project.id, repo=repo, llm=llm, source_ids=["S1", "S9"]
        )
    assert "S9" in str(caught.value.message_zh)


# ── ③ 视频文案（口播稿） ────────────────────────────────────────────────
def test_视频文案缺少分段会被拒():
    with pytest.raises(ValueError) as caught:
        ContentDraft(
            id=new_id("content"),
            project_id=new_id("project"),
            version=1,
            content_type=ContentType.video_copy,
            title="口播文案",
            body="第一段",
            structured_sections={},
            created_at=utcnow(),
        )
    assert "segments" in str(caught.value)


def test_mock模式能生成带分段的视频文案(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)

    run = content_service.generate_content(
        project.id, ContentType.video_copy, repo=repo, llm=llm
    )

    segments = run.content.structured_sections["segments"]
    assert segments and len(segments) >= 1
    assert all("speech" in segment for segment in segments)
    assert run.content.version == 1
    # 主张同样要过来源校验并默认待核实
    assert run.claims
    assert all(claim.review_status is ReviewStatus.needs_review for claim in run.claims)


def test_导出包含视频文案章节(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)
    content_service.generate_content(
        project.id, ContentType.short_video_script, repo=repo, llm=llm
    )
    content_service.generate_content(
        project.id, ContentType.video_copy, repo=repo, llm=llm
    )

    doc = export_service.build_markdown(project.id, repo=repo)

    assert "## 2 短视频脚本" in doc.markdown
    assert "## 3 视频口播文案" in doc.markdown
    assert "### 3.3 分段口播" in doc.markdown
    # 章节号是固定槽位：来源清单仍是 5，社交文案那一槽空着
    assert "## 4 社交平台文案" not in doc.markdown
    assert "## 5 来源清单" in doc.markdown
