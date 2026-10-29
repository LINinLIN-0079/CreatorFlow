"""导出部件勾选（用户反馈：④ 页需要能选择导出哪些内容）。

契约：
- 不传 `parts` = 全含（老行为不变）；
- 传了就按勾选过滤，章节号保持固定槽位（2/3/4/5/6/7），少勾哪类就空着；
- 只勾策略时不该出现「来源清单」「审核记录」这些别的部件的标题。
"""

from __future__ import annotations

from datetime import datetime

from core.enums import ContentType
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

    assert doc.parts == (export_service.PART_STRATEGY,)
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
