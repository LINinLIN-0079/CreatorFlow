"""L5 端到端界面用例：在真实 AppTest 里把「生成 → 审核」点一遍。

单元测试证明 mark_claim 的规则，这里证明**页面上真的接上了**——
评审坐在旁边看演示时，点的就是这个按钮。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.settings import load_settings
from core.enums import ContentType, ReviewStatus
from services.content_service import generate_content
from services.example_service import load_example, load_into_repo
from services.llm_factory import build_llm
from storage.repository import Repository

APP = Path(__file__).resolve().parent.parent / "app.py"


@pytest.fixture()
def seeded(monkeypatch, tmp_path):
    """造一个已生成内容、等待人工审核的项目。"""
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "data" / "ui.db"
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))

    settings = load_settings(dotenv="")
    repo = Repository(db_path)
    repo.init()
    project = load_into_repo(load_example("local_tourism"), repo)
    llm = build_llm(settings)
    for content_type in (ContentType.short_video_script, ContentType.social_post):
        generate_content(project.id, content_type, repo=repo, llm=llm)
    return repo, project


def _open_editor(app: AppTest, project_id: str) -> AppTest:
    app.session_state["creatorflow_project_id"] = project_id
    app.run()
    app.sidebar.radio[0].set_value("③ 内容编辑与审核").run()
    return app


def test_编辑审核页展示待核实主张(seeded):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    assert not app.exception, [e.value for e in app.exception]
    markdown = " ".join(m.value for m in app.markdown)
    assert "待核实" in markdown, "审核页应显示待核实状态"
    assert any(b.label == "✅ 确认无误" for b in app.button), "应渲染出确认按钮"


def test_点击确认会真的改状态并留痕(seeded):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    confirm = [b for b in app.button if b.label == "✅ 确认无误"]
    assert confirm, "没有可点击的确认按钮"
    confirm[0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    # 页面默认停在第一个内容类型（短视频脚本），点的是它的第一条主张
    content = repo.latest_content(project.id, ContentType.short_video_script)
    assert content is not None
    statuses = [c.review_status for c in repo.claims_for_content(content.id)]
    assert ReviewStatus.human_confirmed in statuses, "点按钮后数据库里应出现已人工确认"
    events = [e for e in repo.list_events(project.id) if e.action == "marked_reviewed"]
    assert events, "人工确认必须留下 review_event"
    assert events[0].actor_type == "human"


def test_策略页能点击生成并落到库里(seeded):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("② 策略工作台").run()

    generate = [b for b in app.button if b.label in {"生成传播策略", "生成新版本策略"}]
    assert generate, "策略页应渲染出生成按钮"
    generate[0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    strategy = repo.latest_strategy(project.id)
    assert strategy is not None, "点击后库里应有策略版本"
    assert strategy.version == 1
    assert strategy.content_pillars, "策略应包含内容支柱"


def test_导出页点一下就能拿到文件(seeded, tmp_path):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("④ 导出与历史").run()

    buttons = [b for b in app.button if b.label == "生成 Markdown 导出"]
    assert buttons, "导出页应有导出按钮"
    buttons[0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    files = list((tmp_path / "exports").glob("*.md"))
    assert files, "点击后应在导出目录产生 .md 文件"
    text = files[0].read_text(encoding="utf-8")
    assert "待核实清单" in text
    assert repo.list_exports(project.id), "应写入导出记录"

