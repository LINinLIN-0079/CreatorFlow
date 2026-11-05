"""EXP：导出必须"带着风险出门"。

评审最容易在这里被糊弄——导出一份漂亮的方案，把没核实的部分留在系统里。
所以这些用例盯的不是排版，而是**风险有没有被带出去**。
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

import pytest

from core.enums import ActorType, ContentType, ReviewStatus, SourceType
from core.ids import new_id
from services import export_service
from services.errors import ServiceError
from tests.factories import (
    make_claim,
    make_content,
    make_link,
    make_project,
    make_source,
    make_strategy,
)


@pytest.fixture()
def project(repo):
    project = make_project(name="测试项目", project_type="local_tourism")
    repo.create_project(project)
    return project


@pytest.fixture()
def sources(repo, project):
    demo = make_source(project.id, "S1", title="演示资料（虚构）", is_demo_data=True)
    real = make_source(project.id, "S2", title="访谈记录", source_type=SourceType.user_provided)
    repo.add_source(demo)
    repo.add_source(real)
    return [demo, real]


def _add_content(repo, project, *, specs=None, content_type=ContentType.social_post, version=1, body="正文内容"):
    """specs 是主张参数列表；主张必须挂在真实存在的 content 上，所以先建 draft 再建 claim。"""
    draft = make_content(project.id, content_type=content_type, version=version, body=body)
    claims = []
    links = []
    for seq, spec in enumerate(specs or [], start=1):
        claim = make_claim(draft.id, seq, **spec)
        claims.append(claim)
        for source_id in claim.candidate_source_ids:
            links.append(make_link(claim.id, project.id, source_id))
    repo.add_content_bundle(draft, claims, links)
    return draft, claims


def test_没有内容也能导出且明说尚未生成(repo, project):
    doc = export_service.build_markdown(project.id, repo=repo)

    assert "尚未生成策略" in doc.markdown
    assert "尚未生成" in doc.markdown
    assert doc.total_claim_count == 0
    assert doc.pending_count == 0


def test_文件名符合规则(repo, project, tmp_path):
    result = export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)

    assert re.fullmatch(r"prj_[0-9a-f]{16}_\d{8}-\d{6}_s0-v0-c0-p0\.md", result.filename), result.filename
    assert result.path.exists()


def test_待核实横幅出现在文件开头(repo, project, sources, tmp_path):
    draft, claims = _add_content(
        repo, project, specs=[{"text": "古镇 19:00 有夜游", "candidate_source_ids": ["S1"]}]
    )

    result = export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)
    head = "\n".join(result.doc.markdown.splitlines()[:10])

    assert f"本次导出含 **{len(result.doc.pending)} 条待核实主张**" in head
    assert result.doc.pending_count == 1
    assert result.record.pending_claim_count == 1
    assert result.record.total_claim_count == 1


def test_待核实清单只含待核实项(repo, project, sources, tmp_path):
    draft, claims = _add_content(
        repo,
        project,
        specs=[
            {"text": "待核实的说法", "candidate_source_ids": ["S1"]},
            {"text": "已确认的说法", "candidate_source_ids": ["S2"]},
            {"text": "被驳回的说法"},
        ],
    )
    repo.set_claim_status(claims[1].id, ReviewStatus.human_confirmed)
    repo.set_claim_status(claims[2].id, ReviewStatus.rejected)

    doc = export_service.build_markdown(project.id, repo=repo)
    section = doc.markdown[doc.markdown.index("## 6 待核实清单"):]

    assert "待核实的说法" in section
    assert "已确认的说法" not in section
    assert "被驳回的说法" not in section
    assert doc.pending_count == 1
    assert doc.total_claim_count == 3


def test_已确认主张在正文里写明人工确认(repo, project, sources):
    _draft, claims = _add_content(repo, project, specs=[{"text": "票价 40 元", "candidate_source_ids": ["S2"]}])
    repo.set_claim_status(claims[0].id, ReviewStatus.human_confirmed, note="已与景区电话核实")

    doc = export_service.build_markdown(project.id, repo=repo)

    assert "🟢 已人工确认" in doc.markdown
    assert "已与景区电话核实" in doc.markdown
    assert doc.pending_count == 0


def test_无待核实项时明确写出来(repo, project, sources):
    _draft, claims = _add_content(repo, project, specs=[{"text": "票价 40 元", "candidate_source_ids": ["S1"]}])
    repo.set_claim_status(claims[0].id, ReviewStatus.human_confirmed)

    doc = export_service.build_markdown(project.id, repo=repo)

    assert "本版无待核实项" in doc.markdown


def test_演示资料在导出里被标出来(repo, project, sources):
    doc = export_service.build_markdown(project.id, repo=repo)

    assert "虚构演示数据" in doc.markdown
    assert "是（虚构演示资料）" in doc.markdown
    assert "| S2 | 访谈记录 | user_provided | 否 |" in doc.markdown
    assert doc.has_demo_source is True


def test_导出落记录且哈希与文件一致(repo, project, sources, tmp_path):
    draft, _claims = _add_content(repo, project, specs=[{"text": "一句待核实的话", "candidate_source_ids": ["S1"]}])

    result = export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)
    record = repo.list_exports(project.id)[0]

    assert record.id == result.record.id
    assert record.export_format.value == "markdown"
    assert record.file_path == str(result.path)
    assert record.pending_claim_count == 1
    assert record.total_claim_count == 1
    assert record.post_version == draft.version
    assert len(record.file_sha256) == 64


def test_导出写一条exported事件(repo, project, sources, tmp_path):
    export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)

    events = [e for e in repo.list_events(project.id) if e.action.value == "exported"]
    assert len(events) == 1
    assert events[0].actor_type is ActorType.human
    assert "待核实 0 条" in events[0].note


def test_同一秒重复导出不覆盖(repo, project, sources, tmp_path):
    # 注入固定时间：真实调用取当前秒，两次导出跨秒就会"不冲突"，
    # 那测的是时钟而不是去重逻辑（这条用例曾在全量跑时偶发失败就是这个原因）。
    same_moment = datetime(2026, 10, 29, 15, 18, 23)
    first = export_service.export_markdown(
        project.id, repo=repo, export_dir=tmp_path, now=same_moment
    )
    second = export_service.export_markdown(
        project.id, repo=repo, export_dir=tmp_path, now=same_moment
    )

    assert first.path != second.path
    assert first.path.exists() and second.path.exists()
    assert re.search(r"_\d+\.md$", second.filename)


def test_未知项目直接报错(repo):
    with pytest.raises(ServiceError):
        export_service.build_markdown(new_id("project"), repo=repo)


def test_主张里的竖线和换行不会破坏表格(repo, project, sources):
    _add_content(repo, project, specs=[{"text": "票价 | 40 元\n另需预约", "candidate_source_ids": ["S1"]}])

    doc = export_service.build_markdown(project.id, repo=repo)
    pending_rows = [ln for ln in doc.markdown.splitlines() if ln.startswith("| 社交平台文案 |")]

    assert pending_rows, "待核实表应有这一行"
    assert all(ln.count("|") == 7 for ln in pending_rows), pending_rows
    assert "\n另需预约" not in doc.markdown


def test_文件是UTF8且没有CRLF(repo, project, sources, tmp_path):
    result = export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)
    raw = result.path.read_bytes()

    assert b"\r\n" not in raw
    raw.decode("utf-8")


def test_预览不落盘(repo, project, sources, tmp_path):
    export_dir = tmp_path / "exports"
    doc = export_service.build_markdown(project.id, repo=repo)

    assert doc.markdown.startswith("# ")
    assert not export_dir.exists()
    assert repo.list_exports(project.id) == []


def test_导出不含密钥形状的字符串(repo, project, sources, tmp_path):
    result = export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)

    assert "sk-" not in result.doc.markdown
    assert "Authorization" not in result.doc.markdown


def test_策略七个小节都出现在导出里(repo, project, sources):
    strategy = make_strategy(
        project.id,
        version=1,
        objective="两周内产出三条可直接发布的文案",
        audience_insights=[{"text": "受众关心交通", "is_assumption": True}],
        key_messages=[{"text": "半天也够玩", "priority": 1}],
        content_pillars=[{"name": "行程可行性", "angle": "拆时间与交通"}],
        channel_plan=[{"platform": "小红书", "cadence": "每周 2 条", "note": "图文优先"}],
        execution_checklist=[{"step": "拍空镜", "owner": "本人", "due_hint": "10-30"}],
        missing_information=["停车收费是否有变"],
    )
    repo.add_strategy(strategy)

    doc = export_service.build_markdown(project.id, repo=repo)

    for heading in ("### 1.1 传播目标", "### 1.2 受众洞察", "### 1.5 渠道计划", "### 1.7 仍需补充的信息"):
        assert heading in doc.markdown
    assert "〔假设，待验证〕 受众关心交通" in doc.markdown
    assert "（优先级 1）" in doc.markdown
    assert "行程可行性" in doc.markdown and "拆时间与交通" in doc.markdown
    assert "每周 2 条" in doc.markdown
    assert "拍空镜" in doc.markdown
    assert "停车收费是否有变" in doc.markdown
    assert doc.strategy_version == 1


def test_分镜与话题标签各自渲染(repo, project, sources):
    shots = [{"no": 1, "duration_s": 3, "visual": "古镇航拍", "vo": "半小时车程", "on_screen": "周末就够"}]
    video = make_content(
        project.id,
        content_type=ContentType.short_video_script,
        version=1,
        structured_sections={"shots": shots},
    )
    repo.add_content_bundle(video, [])
    post = make_content(
        project.id,
        content_type=ContentType.social_post,
        version=1,
        structured_sections={"hashtags": ["淄博", "#周边游"]},
    )
    repo.add_content_bundle(post, [])

    doc = export_service.build_markdown(project.id, repo=repo)

    assert "### 2.3 分镜" in doc.markdown
    assert "古镇航拍" in doc.markdown
    assert "### 4.3 话题标签" in doc.markdown
    assert "#淄博 #周边游" in doc.markdown



def test_有审核事件时导出不崩且记录状态变化(repo) -> None:
    """真 bug 回归：mark_claim 产生的 review_event 里 before_status 是 str，
    导出渲染曾经对它取 .value -> AttributeError: 'str' object has no attribute 'value'。
    """
    from services import review_service

    project = make_project(name="审核后导出")
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))
    # F-07 之后，没有已核实来源的主张不允许被确认——这里补一条真实来源，
    # 让本用例仍然只验证「导出渲染审核事件」这件事。
    _draft, claims = _add_content(
        repo,
        project,
        specs=[{"text": "帆布包为 12 安棉帆布[S1]", "candidate_source_ids": ["S1"]}],
    )
    claim = claims[0]

    review_service.mark_claim(
        claim.id, "human_confirmed", repo=repo, note="已电话确认"
    )

    doc = export_service.build_markdown(project.id, repo=repo)
    assert "待核实" in doc.markdown
    section = doc.markdown[doc.markdown.index("## 7 审核记录") :]
    assert "待核实 → 已人工确认" in section
    assert "local_user" in section


# --- S-04：导出目录不再能随手写到系统盘任意位置 -------------------------------


def test_导出目录只能落在项目或用户目录下(monkeypatch, tmp_path):
    monkeypatch.setattr(export_service, "ROOT", tmp_path)
    folder = export_service.resolve_export_dir("exports/交付")
    assert folder == (tmp_path / "exports" / "交付").resolve()


def test_导出目录指到项目与用户目录之外时明确拒绝(project, repo):
    system_root = Path(os.environ.get("SystemRoot", "C:/"))
    outside = system_root / "CreatorFlow-export-should-not-exist"
    with pytest.raises(ServiceError) as info:
        export_service.export_markdown(project.id, repo=repo, export_dir=outside)
    assert "只能放在项目目录或用户目录下" in str(info.value)
    assert not outside.exists(), "被拒绝的目录不应该被创建"


def test_导出目录指到文件时明确报错(project, repo, tmp_path):
    target = tmp_path / "not-a-folder.md"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(ServiceError, match="不是文件夹"):
        export_service.export_markdown(project.id, repo=repo, export_dir=target)


def test_导出目录为空时明确报错():
    with pytest.raises(ServiceError, match="不能为空"):
        export_service.resolve_export_dir("   ")


def test_相对导出目录按项目根解释(project, repo, monkeypatch, tmp_path):
    """双击启动时工作目录可能就是安装目录，也可能不是；相对路径必须稳定落在项目里。"""
    monkeypatch.setattr(export_service, "ROOT", tmp_path)
    result = export_service.export_markdown(project.id, repo=repo, export_dir="交付/exports")
    assert result.path.parent == (tmp_path / "交付" / "exports").resolve()
    assert result.path.exists()


def test_写库失败时删掉刚写的导出文件(project, sources, repo, tmp_path, monkeypatch):
    """F-11：不能出现「磁盘上有文件、库里没有记录」的半成品。"""

    def boom(*args, **kwargs):
        raise RuntimeError("库写坏了")

    monkeypatch.setattr(repo, "add_export", boom)
    with pytest.raises(RuntimeError):
        export_service.export_markdown(project.id, repo=repo, export_dir=tmp_path)
    assert list(tmp_path.glob("*.md")) == [], "写库失败后不应该留下导出的 md"
