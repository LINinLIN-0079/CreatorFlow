"""界面冒烟（有数据）：四个页面在"消息已提取、已审核、图谱已建、导出过一次"时也能正常渲染。

空数据渲染只能证明"没炸"，有数据才碰得到真正的排版分支：
实体卡片的按钮、图谱的 iframe、导出的下载按钮，都在这一层。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import load_settings
from core.enums import ExportFormat
from services import export_service, extract_service, graph_service, review_service
from services.ingest_service import Draft, import_messages
from services.llm_factory import build_llm
from storage.repository import Repository

PAGES = ["① 导入与提取", "② 人工审核", "③ 信息图谱", "④ 导出"]


@pytest.fixture()
def seeded_db(tmp_path, monkeypatch):
    """用真实服务铺一条数据：消息 → 提取 → 全部采纳 → 建图 → 导出。"""
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "ui.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CREATORFLOW_LLM_MODE", "mock")
    settings = load_settings(dotenv="")
    repo = Repository(settings.db_path)
    repo.init()
    message = import_messages(
        repo,
        [
            Draft(
                text=(
                    "云水镇文旅项目推进会（2026年4月12日）。青禾文旅发展有限公司提出「慢行环线」方案，"
                    "起点在云水镇码头。林岚老师说，云水镇老街全长3.2公里。"
                ),
                title="推进会纪要",
            )
        ],
    )[0]
    llm = build_llm(settings)
    extract_service.extract_message(repo, message, llm)
    review_service.approve_message(repo, message.id)
    graph_service.rebuild(repo)
    export_service.export_formats(repo, settings, [ExportFormat.markdown, ExportFormat.html])
    return settings


def _run(page: str):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=40)
    at.query_params["page"] = page
    at.run()
    return at


@pytest.mark.parametrize("page", PAGES)
def test_pages_render_with_data(seeded_db, page):
    at = _run(page)
    assert not at.exception, f"{page} 在有数据时渲染失败：{at.exception}"
    assert at.title


def test_review_page_shows_candidates(seeded_db):
    at = _run("② 人工审核")
    assert not at.exception
    assert at.button, "审核页应该有采纳/驳回按钮"


def test_extract_button_works_from_ui(seeded_db):
    """点一次「AI 提取这条」——渲染路径里的回调也要能跑通。

    这一条是补出来的：之前只验证"页面能打开"，结果 `_messages_block` 里
    少传了 settings，只有点按钮时才会炸，冒烟测试完全看不见。
    """
    at = _run("① 导入与提取")
    assert not at.exception
    target = next(button for button in at.button if "AI 提取这条" in str(button.label))
    target.click()
    at.run()
    assert not at.exception


def test_export_page_uses_default_formats_from_settings(seeded_db):
    """设置页选了什么，④ 页打开时就默认勾上什么。"""
    from services import preferences

    preferences.save(
        seeded_db.db_path.parent,
        preferences.Preferences(default_formats=("mermaid",)),
    )
    at = _run("④ 导出")
    assert not at.exception
    boxes = {str(box.label): box.value for box in at.checkbox}
    mermaid = next(value for label, value in boxes.items() if "Mermaid" in label)
    markdown = next(value for label, value in boxes.items() if "Markdown" in label)
    assert mermaid is True
    assert markdown is False


def test_graph_page_has_editable_profile_and_no_text_list(seeded_db):
    """图谱页只留"图 + 节点档案 + 版本"，那段会跟图失步的文字版清单已经删掉。"""
    at = _run("③ 信息图谱")
    assert not at.exception, at.exception
    texts = [
        str(item.value)
        for item in list(at.markdown) + list(at.caption)
        if not str(item.value).lstrip().startswith("<style")
    ]
    joined = "\n".join(texts)
    assert "节点档案" in joined
    # 主题 CSS 的注释里还留着「文字版清单」四个字，所以只看正文元素
    assert "文字版清单" not in joined
    # 档案表单：名称 / 说明 / 自定义字段都要能编辑
    assert len(at.text_input) >= 2
    assert len(at.text_area) >= 2
    assert at.selectbox, "要有可选的节点与分类"


def test_saved_profile_rename_shows_up_in_picker(seeded_db):
    """改了名之后，下拉里立刻是新名字——不然用户会以为没保存成功。"""
    settings = load_settings(dotenv="")
    repo = Repository(settings.db_path)
    node = repo.list_nodes()[0]
    graph_service.save_profile(
        repo,
        node_key=node.key,
        name="改过的名字",
        etype=node.etype,
        description=node.description,
        aliases=node.aliases,
        extras={},
    )
    at = _run("③ 信息图谱")
    assert not at.exception, at.exception
    options = " ".join(str(item) for box in at.selectbox for item in box.options)
    assert "改过的名字" in options
