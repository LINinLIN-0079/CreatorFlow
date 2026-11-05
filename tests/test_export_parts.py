"""导出部件勾选（用户反馈：④ 页需要能选择导出哪些内容）。

契约：
- 不传 `parts` = 全含（老行为不变）；
- 传了就按勾选过滤，章节号保持固定槽位（2/3/4/5/6/7），少勾哪类就空着；
- 只勾策略时不该出现「来源清单」「审核记录」这些别的部件的标题。
"""

from __future__ import annotations

from datetime import datetime

from core.enums import ContentType, ReviewStatus
from services import export_service
from tests.factories import (
    make_claim,
    make_content,
    make_link,
    make_project,
    make_source,
)


def _setup(repo) -> tuple[str, object]:
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1", title="规格表"))

    draft = make_content(
        project.id,
        content_type=ContentType.short_video_script,
        body="脚本正文" * 30,
        structured_sections={
            "shots": [{"no": 1, "duration_s": 5, "visual": "近景", "vo": "先别急"}]
        },
    )
    claim = make_claim(draft.id, 1, text="帆布包主体为12安棉帆布。", candidate_source_ids=["S1"])
    link = make_link(claim.id, project.id, "S1")
    repo.add_content_bundle(draft, [claim], [link])
    return project.id, draft


def test_默认导出全部部件(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(project_id, repo=repo)

    assert set(doc.parts) == set(export_service.PARTS)
    assert "## 5 来源清单" in doc.markdown
    assert "## 7 审核记录" in doc.markdown


def test_只勾策略时不出别的部件(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(
        project_id, repo=repo, parts=frozenset({export_service.PART_STRATEGY})
    )

    # 待核实清单固定附带（第 6 节），不属于用户可勾选的部分。
    assert doc.parts == (export_service.PART_STRATEGY, export_service.PART_PENDING)
    assert "## 6 待核实清单" in doc.markdown
    assert "来源清单" not in doc.markdown
    assert "审核记录" not in doc.markdown
    assert "## 8 说明" in doc.markdown  # 说明永远在，读者要知道这份文件的边界


def test_勾了脚本与待核实但没勾来源清单(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(
        project_id,
        repo=repo,
        parts=frozenset({export_service.PART_VIDEO, export_service.PART_PENDING}),
    )

    assert "## 2 短视频脚本" in doc.markdown
    assert "## 5 来源清单" not in doc.markdown
    assert "## 6 待核实清单" in doc.markdown
    assert "本版无待核实项" not in doc.markdown  # 有一条主张尚未人工确认


def test_导出落盘时也只写勾选的部分(repo, tmp_path) -> None:
    project_id, _ = _setup(repo)
    result = export_service.export_markdown(
        project_id,
        repo=repo,
        export_dir=tmp_path,
        parts=frozenset({export_service.PART_STRATEGY}),
        now=datetime(2026, 10, 29, 20, 0, 0),
    )

    text = result.path.read_text(encoding="utf-8")
    assert "审核记录" not in text
    assert result.record.pending_claim_count == 0  # 没勾内容部件 → 没有待核实主张进文件
    assert result.path.name.startswith("prj_")


# --- 回归：待核实清单不可关闭、事实状态不许谎报（旧实现把"没导出的内容"也算进总数） ---


def test_待核实清单不能通过勾选关掉(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(
        project_id, repo=repo, parts=frozenset({export_service.PART_VIDEO})
    )

    assert "## 6 待核实清单" in doc.markdown
    section = doc.markdown[doc.markdown.index("## 6 待核实清单"):]
    assert "帆布包主体为12安棉帆布。" in section


def test_单勾策略不再谎报已人工确认(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(
        project_id, repo=repo, parts=frozenset({export_service.PART_STRATEGY})
    )

    # 旧实现：总主张按三个类型全算，待核实只算勾选的 → 输出 "0/1 条已人工确认"。
    assert "已人工确认" not in doc.markdown
    assert "本次没有导出内容稿" in doc.markdown
    assert doc.total_claim_count == 0
    assert doc.pending_count == 0


def test_事实状态分三档且驳回不算已确认(repo) -> None:
    project_id, draft = _setup(repo)
    claim = repo.claims_for_content(draft.id)[0]
    repo.set_claim_status(claim.id, ReviewStatus.rejected)

    doc = export_service.build_markdown(
        project_id, repo=repo, parts=frozenset({export_service.PART_VIDEO})
    )

    assert "- 事实状态：已确认 0 条 / 待核实 0 条 / 已驳回 1 条" in doc.markdown
    assert "1/1 条已人工确认" not in doc.markdown


def test_默认导出的事实状态如实分档(repo) -> None:
    project_id, _ = _setup(repo)
    doc = export_service.build_markdown(project_id, repo=repo)

    assert "- 事实状态：已确认 0 条 / 待核实 1 条 / 已驳回 0 条" in doc.markdown
    assert "- 当前版本：短视频 v" in doc.markdown
    assert "策略 v" not in doc.markdown.split("## 1")[0]  # 没生成策略就不写策略版本
