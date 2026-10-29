"""导出页按版本选（用户反馈："导出无法选择导出部分的版本"）。

这是 **UI 级** 用例：不直接调 `build_markdown`，而是用 AppTest 真的在 ④ 页把
「短视频脚本」那一格从「最新」改成 v1，再点导出，然后回库检查：
`export_record.video_version` 与文件名里的 `-v1-` 都必须是 1。

为什么非要在 UI 层测：`build_markdown(..., video_version=1)` 单测通过，
只证明函数会挑版本；用户点的是下拉框，选完值有没有真的传下去，只有把页面跑起来才知道。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.settings import load_settings
from core.enums import ContentType
from services import export_service
from storage.repository import Repository
from tests.factories import make_content, make_project, make_strategy

APP = Path(__file__).resolve().parent.parent / "app.py"


@pytest.fixture()
def seeded(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "data" / "ui.db"
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))

    load_settings(dotenv="")
    repo = Repository(db_path)
    repo.init()
    project = make_project()
    repo.create_project(project)
    repo.add_strategy(make_strategy(project.id, version=1, objective="旧策略"))
    repo.add_strategy(make_strategy(project.id, version=2, objective="新策略"))

    for version, body in ((1, "第一版脚本正文" * 10), (2, "第二版脚本正文" * 10)):
        repo.add_content(
            make_content(
                project.id,
                content_type=ContentType.short_video_script,
                version=version,
                body=body,
                structured_sections={
                    "shots": [{"no": 1, "duration_s": 5, "visual": "近景", "vo": "先别急"}]
                },
            )
        )
    return repo, project


def _goto_export(app: AppTest) -> None:
    app.sidebar.radio[0].set_value("④ 导出与历史").run()


def _picker(app: AppTest, label: str):
    for box in app.selectbox:
        if box.label == label:
            return box
    raise AssertionError(f"没找到下拉框：{label}（现有：{[b.label for b in app.selectbox]}）")


def test_页面上能把脚本换回旧版本并导出(seeded) -> None:
    repo, project = seeded

    app = AppTest.from_file(str(APP), default_timeout=60)
    app.run()
    _goto_export(app)
    assert not app.exception, [e.value for e in app.exception]

    picker = _picker(app, "短视频脚本")
    assert picker.value is None, "默认应该是「最新」"

    picker.set_value(1).run()
    app.button[0].click().run()
    assert not app.exception, [e.value for e in app.exception]

    records = repo.list_exports(project.id)
    assert len(records) == 1
    assert records[0].video_version == 1, "页面上选了 v1，记录里就不能是别的"
    assert "-v1-" in records[0].file_path

    text = Path(records[0].file_path).read_text(encoding="utf-8")
    assert "第一版脚本正文" in text
    assert "第二版脚本正文" not in text


def test_只勾策略时不显示别的版本下拉(seeded) -> None:
    repo, project = seeded

    app = AppTest.from_file(str(APP), default_timeout=60)
    app.run()
    _goto_export(app)

    app.multiselect[0].set_value([export_service.PART_STRATEGY]).run()
    labels = [box.label for box in app.selectbox]
    assert "传播策略" in labels
    assert "短视频脚本" not in labels
