"""导出按版本选（用户反馈：④ 页只能选「导出哪些部分」，选不了版本）。

契约：
- 四个 `*_version` 参数默认 None = 最新，老行为不变；
- 给了版本号就取那一版，**正文、记录、文件名**三处必须一致；
- 选了一个不存在的版本要报中文错，不能静默退回最新（否则用户以为导出了旧版，
  实际拿到的是刚改坏的新版——这正是要防止的事）；
- 该部件没勾选时，给的版本号不起作用也不报错。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.enums import ContentType
from services import export_service
from services.errors import ServiceError
from tests.factories import make_content, make_link, make_claim, make_project, make_strategy


def _setup(repo) -> str:
    project = make_project()
    repo.create_project(project)

    for version, objective in ((1, "旧策略：先把规格讲清楚"), (2, "新策略：主打送礼场景")):
        repo.add_strategy(
            make_strategy(project.id, version=version, objective=objective)
        )

    for version, body in ((1, "第一版脚本正文" * 10), (2, "第二版脚本正文" * 10)):
        draft = make_content(
            project.id,
            content_type=ContentType.short_video_script,
            version=version,
            body=body,
            structured_sections={
                "shots": [{"no": 1, "duration_s": 5, "visual": "近景", "vo": "先别急"}]
            },
        )
        repo.add_content(draft)

    for version in (1, 2):
        repo.add_content(
            make_content(
                project.id,
                content_type=ContentType.video_copy,
                version=version,
                body="口播正文" * 20,
                structured_sections={
                    "segments": [{"no": 1, "speech": "先别急", "duration_s": 5, "shot_no": 1}]
                },
            )
        )

    return project.id


def test_默认导出最新版(repo) -> None:
    project_id = _setup(repo)
    doc = export_service.build_markdown(project_id, repo=repo)

    assert doc.strategy_version == 2
    assert doc.video_version == 2
    assert doc.copy_version == 2
    assert "新策略：主打送礼场景" in doc.markdown
    assert "第二版脚本正文" in doc.markdown


def test_可以导出旧版策略与旧版脚本(repo) -> None:
    project_id = _setup(repo)
    doc = export_service.build_markdown(
        project_id, repo=repo, strategy_version=1, video_version=1, copy_version=1
    )

    assert doc.strategy_version == 1
    assert doc.video_version == 1
    assert doc.copy_version == 1
    assert "旧策略：先把规格讲清楚" in doc.markdown
    assert "新策略：主打送礼场景" not in doc.markdown
    assert "第一版脚本正文" in doc.markdown
    assert "第二版脚本正文" not in doc.markdown


def test_落盘记录与文件名都记所选版本(repo, tmp_path: Path) -> None:
    project_id = _setup(repo)
    result = export_service.export_markdown(
        project_id,
        repo=repo,
        export_dir=tmp_path,
        strategy_version=1,
        video_version=1,
        copy_version=1,
        now=datetime(2026, 10, 29, 20, 30, 0, tzinfo=timezone.utc),
    )

    assert result.filename.endswith("_s1-v1-c1-p0.md")
    assert result.record.strategy_version == 1
    assert result.record.video_version == 1
    assert result.record.copy_version == 1

    saved = repo.list_exports(project_id)[0]
    assert saved.copy_version == 1
    text = Path(result.path).read_text(encoding="utf-8")
    assert "第一版脚本正文" in text


def test_选不存在的版本要报错不能静默退回(repo) -> None:
    project_id = _setup(repo)

    with pytest.raises(ServiceError) as excinfo:
        export_service.build_markdown(project_id, repo=repo, video_version=99)
    assert "没有 v99" in excinfo.value.message_zh

    with pytest.raises(ServiceError):
        export_service.build_markdown(project_id, repo=repo, strategy_version=99)


def test_没勾选该部件时版本号不起作用(repo) -> None:
    project_id = _setup(repo)
    doc = export_service.build_markdown(
        project_id,
        repo=repo,
        parts=frozenset({export_service.PART_STRATEGY}),
        video_version=1,  # 脚本没勾选，这个版本号不应影响任何东西
    )

    assert doc.parts == (export_service.PART_STRATEGY, export_service.PART_PENDING)
    assert "## 2 短视频脚本" not in doc.markdown.split("## 5")[0]
