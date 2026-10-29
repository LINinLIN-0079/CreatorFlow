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
from core.llm_io import ContentOut
from core.workflow import PipelineError, check_content_detail, content_draft_from_out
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

def _shot(no: int, **extra: object) -> dict[str, object]:
    """按预设的分镜字段集造一条镜头：没给的字段用合规默认值。"""
    start, end = (no - 1) * 5, no * 5
    base: dict[str, object] = {
        "no": no,
        "duration_s": 5,
        "timecode": f"{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}",
        "shot_size": "近景",
        "audio": "轻快钢琴 + 鼓点",
        "visual": f"画面 {no}",
        "vo": f"口播 {no}",
        "on_screen": "标题",
    }
    base.update(extra)
    return base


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
    script = content_service.generate_content(
        project.id, ContentType.short_video_script, repo=repo, llm=llm
    ).content

    run = content_service.generate_content(
        project.id, ContentType.video_copy, repo=repo, llm=llm, script_id=script.id
    )

    shots = script.structured_sections["shots"]
    segments = run.content.structured_sections["segments"]
    # 口播稿必须逐镜对应：段数 = 镜数，shot_no 用脚本镜号
    assert len(segments) == len(shots)
    assert [segment["shot_no"] for segment in segments] == [shot["no"] for shot in shots]
    assert all("speech" in segment for segment in segments)
    assert run.content.version == 1
    # 主张同样要过来源校验并默认待核实
    assert run.claims
    assert all(claim.review_status is ReviewStatus.needs_review for claim in run.claims)


def test_没有脚本时不能生成口播文案(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)

    with pytest.raises(ServiceError, match="还没有短视频脚本"):
        content_service.generate_content(
            project.id, ContentType.video_copy, repo=repo, llm=llm
        )


def test_口播稿段数与脚本镜数不一致会被判不合格(repo, settings):
    project = _seed(repo)
    llm = LLMClient(settings)
    script = content_service.generate_content(
        project.id, ContentType.short_video_script, repo=repo, llm=llm
    ).content

    # 只写两段，而脚本有 8 个分镜：按"逐镜对应"的要求应当被拦下
    thin = ContentOut(
        title="测试口播稿",
        body="第一段念完。" * 40,
        structured_sections={
            "segments": [
                {"no": 1, "speech": "第一段台词，能直接念出来的一段话。", "duration_s": 5, "shot_no": 1},
                {"no": 2, "speech": "第二段台词，同样是能直接念出来的话。", "duration_s": 5, "shot_no": 2},
            ]
        },
    )
    with pytest.raises(PipelineError, match="分镜"):
        content_draft_from_out(
            project.id, 1, ContentType.video_copy, thin, strict=True
        )
    # 严格档通过 check_content_detail 走的是同一套判断
    with pytest.raises(ValueError, match="分镜"):
        check_content_detail(thin, ContentType.video_copy, expected_shots=len(script.structured_sections["shots"]))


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


# --- 第三轮补充：模型用一句话糊过去时，严格模式要拒收（用户反馈"完全不够详尽"）


def test_严格模式拒收只有三个分镜的脚本() -> None:
    out = ContentOut(
        title="测试",
        body="这条视频讲清了包多大、能装什么、什么材质。",
        structured_sections={
            "shots": [
                _shot(1, visual="展示", vo="介绍一下")
            ]
        },
    )
    with pytest.raises(PipelineError, match="分镜"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out, strict=True)


def test_严格模式拒收正文太短的脚本() -> None:
    shots = [_shot(index) for index in range(1, 9)]
    out = ContentOut(title="测试", body="太短了。", structured_sections={"shots": shots})
    with pytest.raises(PipelineError, match="字数|字"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out, strict=True)


def test_严格模式拒收缺时间码或景别不规范的分镜() -> None:
    no_timecode = [_shot(index, timecode="") for index in range(1, 7)]
    out = ContentOut(
        title="测试",
        body="这一条正文够长，用来满足正文长度下限。" * 20,
        structured_sections={"shots": no_timecode},
    )
    with pytest.raises(PipelineError, match="时间码"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out, strict=True)

    bad_size = [_shot(index, shot_size="中近景偏特") for index in range(1, 7)]
    out2 = ContentOut(
        title="测试",
        body="这一条正文够长，用来满足正文长度下限。" * 20,
        structured_sections={"shots": bad_size},
    )
    with pytest.raises(PipelineError, match="景别"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out2, strict=True)

    # 注：单句超长现在会被自动按句拆开（见 test_vo_sentence.py），
    # 所以这里改成"整段口播塞了四五十字"这种真的该压短的情况。
    # 一镜塞五句（合计 65 字）——单句都合规，但整段远超"一镜最多两句"的容量
    long_vo = [
        _shot(index, vo="，".join(["这一句口播有十六个字的长度"] * 5))
        for index in range(1, 7)
    ]
    out3 = ContentOut(
        title="测试",
        body="这一条正文够长，用来满足正文长度下限。" * 20,
        structured_sections={"shots": long_vo},
    )
    with pytest.raises(PipelineError, match="口播"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out3, strict=True)


def test_严格模式拒收只有两段的口播文案() -> None:
    out = ContentOut(
        title="测试",
        body="第一段念完，第二段也念完。",
        structured_sections={
            "segments": [
                {"no": 1, "speech": "第一段台词，能直接念出来的一段话。", "duration_s": 8, "shot_no": 1},
                {"no": 2, "speech": "第二段台词，同样是能直接念出来的话。", "duration_s": 8, "shot_no": 2},
            ]
        },
    )
    with pytest.raises(PipelineError, match="段"):
        content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.video_copy, out, strict=True)


def test_非严格模式保留旧的宽松行为() -> None:
    """单元级流程测试一直用短样例，不能因为交付门槛把它们全打翻。"""
    out = ContentOut(
        title="测试",
        body="正文很短。",
        structured_sections={"shots": [_shot(1, visual="v", vo="o")]},
    )
    draft = content_draft_from_out("prj_1f4c9a7b2e6d8053", 1, ContentType.short_video_script, out)
    assert draft.body == "正文很短。"
