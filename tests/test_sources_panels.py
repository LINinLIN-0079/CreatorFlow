"""① 页新增的两个入口：图片读图、联网检索候选。

这层测的是"按钮接上了、状态存对了、入库类型记对了"，读图与检索的 HTTP 细节
在 `tests/test_vision_service.py` / `tests/test_search_service.py` 里各自验证。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.settings import load_settings
from services.example_service import load_example, load_into_repo
from services.search_service import SearchHit
from services.vision_service import ImageAnalysis
from storage.database import connect
from storage.repository import Repository
from ui import project_page

APP = Path(__file__).resolve().parent.parent / "app.py"


@pytest.fixture()
def project(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "data" / "sources.db"
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CREATORFLOW_UPLOAD_DIR", str(tmp_path / "uploads"))
    repo = Repository(db_path)
    repo.init()
    return repo, load_into_repo(load_example("cultural_product"), repo)


def _open(app: AppTest, project_id: str) -> AppTest:
    app.session_state["creatorflow_project_id"] = project_id
    app.run()
    return app


def test_页面提供读图与检索两个入口(project):
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)
    assert not app.exception, [e.value for e in app.exception]
    labels = [e.label for e in app.expander]
    assert any("导入图片" in x for x in labels), labels
    assert any("联网检索" in x for x in labels), labels


def test_检索关闭时给的是可执行的替代路径(project):
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)
    text = " ".join(c.value for c in app.caption) + " ".join(m.value for m in app.markdown)
    assert "联网检索未开启" in text
    assert "粘贴" in text, "关闭检索时必须告诉用户还能粘贴资料"


def test_读图成功后可以核对并入库(project, monkeypatch, tmp_path):
    repo, proj = project

    def fake_analyze(settings, *, image_path, note="", **kwargs):
        Path(image_path).write_bytes(b"fake")
        return ImageAnalysis(text="## 关键信息\n- 尺寸 38x34cm", model="vl", latency_ms=12)

    monkeypatch.setattr(project_page, "analyze_image", fake_analyze)

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)

    # 直接种入"已经读完"的状态：file_uploader 在 AppTest 里没有可靠的赋值接口，
    # 而这里要验的是"读完之后那一屏"的行为（核对 → 改 → 入库）。
    app.session_state["cf_image_result"] = {
        "project_id": proj.id,
        "filename": "价签.png",
        "model": "vl",
        "latency_ms": 12,
        "text": "## 关键信息\n- 尺寸 38x34cm",
    }
    app.run()
    assert not app.exception, [e.value for e in app.exception]

    commit = [b for b in app.button if b.label == "确认入库"]
    assert commit, "读完图后应有『确认入库』按钮"
    texts = [t for t in app.text_area if "识别结果" in t.label]
    assert texts, "应有一个可编辑的识别结果框"
    texts[0].set_value("## 关键信息\n- 尺寸 38x34cm（人工核对过）")
    commit[0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    sources = repo.list_sources(proj.id)
    added = [s for s in sources if s.source_type == "image_analysis"]
    assert len(added) == 1, [s.source_type for s in sources]
    assert "人工核对过" in added[0].content
    assert added[0].is_demo_data is False


def test_勾选检索候选后按勾选数量入库(project):
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = proj.id
    app.session_state["cf_search_hits"] = {
        "project_id": proj.id,
        "query": "风筝纹样 帆布包",
        "hits": (
            SearchHit(title="候选一", url="https://a.example/1", snippet="摘要一"),
            SearchHit(title="候选二", url="https://a.example/2", snippet="摘要二"),
        ),
        "note": "",
        "latency_ms": 5,
    }
    app.run()
    assert not app.exception, [e.value for e in app.exception]

    boxes = [c for c in app.checkbox if c.label.startswith(("1.", "2."))]
    assert len(boxes) == 2, [c.label for c in app.checkbox]
    boxes[0].set_value(True)
    boxes[1].set_value(False)
    commit = [b for b in app.button if b.label == "把勾选的加入资料"]
    assert commit, "候选区应有入库按钮"
    commit[0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    added = [s for s in repo.list_sources(proj.id) if s.source_type == "web_search"]
    assert len(added) == 1, [s.title for s in added]
    assert added[0].title == "候选一"
    assert "https://a.example/1" in added[0].content, "正文里要留出处，便于人工核对"


def test_入库的检索资料带_web_search_类型且能被_schema_接受(project):
    repo, proj = project
    repo.add_source(
        __import__("core.schemas", fromlist=["SourceDocument"]).SourceDocument(
            project_id=proj.id,
            source_id="S9",
            title="检索入库",
            content="（检索结果出处：https://x.example）",
            source_type="web_search",
            is_demo_data=False,
            created_at=__import__("core.ids", fromlist=["utcnow"]).utcnow(),
        )
    )
    conn = connect(repo.db_path)
    row = conn.execute(
        "SELECT source_type FROM source_document WHERE project_id=? AND source_id='S9'",
        (proj.id,),
    ).fetchone()
    assert row["source_type"] == "web_search"


def test_两个新服务的新增配置项有默认值():
    settings = load_settings(dotenv="")
    assert settings.search_provider == "none"
    assert settings.search_enabled is False
    assert settings.effective_vision_model == settings.model

def test_检索关闭时页面给出粘贴兜底说明(project, monkeypatch, tmp_path):
    """默认「关闭（不联网）」时，① 页必须说清"还能粘贴"，不能只留一句未开启。"""
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app = _open(app, proj.id)
    assert not app.exception, [e.value for e in app.exception]
    text = " ".join(m.value for m in app.markdown) + " ".join(c.value for c in app.caption)
    assert "关闭（不联网）" in text
    assert "添加一条资料" in text


def test_选了服务但端点缺失时给出原因(project, monkeypatch, tmp_path):
    """custom 没有默认地址；这种"选了服务却缺端点"的情况要明说原因与修法。"""
    repo, proj = project
    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "custom")
    monkeypatch.setenv("CREATORFLOW_SEARCH_ENDPOINT", "")
    settings = load_settings(dotenv="")
    assert settings.search_enabled is False

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app = _open(app, proj.id)
    text = " ".join(w.value for w in app.warning)
    assert "没有可用的端点" in text, text

def test_来源页有让_AI_查资料入口(project):
    """入口必须在，否则用户根本不知道有"搜→读→总结"这条路。"""
    repo, proj = project
    app = _open(AppTest.from_file(str(APP), default_timeout=30), proj.id)
    labels = " ".join(str(getattr(e, "label", "")) for e in app.expander)
    assert "让 AI 查资料" in labels


def test_未开检索时研究面板给的是去开检索的指引(project):
    repo, proj = project  # 默认 provider=none
    app = _open(AppTest.from_file(str(APP), default_timeout=30), proj.id)
    text = " ".join(c.value for c in app.caption)
    assert "检索服务" in text and "下拉选完就生效" in text


def test_点开始查能真正跑起来(project, monkeypatch):
    """回归：`_research_panel` 里漏 import get_llm，点「开始查」会 NameError。

    这条用例的价值不在"能不能查"，而在于**把按钮真正按下去**——之前所有
    面板用例都只断言"控件在不在"，没人按过这个按钮，于是漏 import 这类
    错误在 223 条用例里全绿的情况下照样能进到用户手上。
    """
    from core.llm_io import ResearchBriefOut
    from services.research_service import ResearchResult

    repo, proj = project
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(repo.db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(repo.db_path.parent / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(repo.db_path.parent / "logs"))
    monkeypatch.setenv("CREATORFLOW_UPLOAD_DIR", str(repo.db_path.parent / "uploads"))
    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setenv("CREATORFLOW_SEARCH_API_KEY", "sk-test-0123456789")

    called = {}

    def fake_run_research(settings, llm, **kwargs):
        called["question"] = kwargs["question"]
        return ResearchResult(
            question=kwargs["question"],
            queries=["章丘 大葱 种植面积"],
            docs=(),
            brief=ResearchBriefOut(
                summary="章丘大葱以绣惠镇一带为主产区。",
                key_points=["主产区在绣惠镇"],
                caveats=["具体年份数据未核实"],
                used_ids=[],
            ),
            provider="deepseek",
            elapsed_ms=12.0,
        )

    monkeypatch.setattr(project_page, "run_research", fake_run_research)

    app = _open(AppTest.from_file(str(APP), default_timeout=30), proj.id)
    assert not app.exception, [e.value for e in app.exception]
    app.text_input(key=f"cf_research_q_{proj.id}").set_value("查一下章丘大葱")
    app.run()
    buttons = [b for b in app.button if b.label.strip() == "开始查"]
    assert buttons, "找不到「开始查」按钮"
    buttons[0].click()
    app.run()

    assert not app.exception, [e.value for e in app.exception]
    assert called.get("question") == "查一下章丘大葱"
    assert "章丘大葱以绣惠镇一带为主产区" in " ".join(m.value for m in app.markdown)

# ── 本轮反馈新增的页面入口 ────────────────────────────────────────────
def test_资料可以点开查看与修改(project):
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)
    assert not app.exception, [e.value for e in app.exception]
    labels = [e.label for e in app.expander]
    assert any("查看 / 修改" in x for x in labels), labels

    # 展开后应有"选一条资料"下拉 + 可编辑的标题/正文
    assert any("选一条资料" in str(s.label) for s in app.selectbox), [
        s.label for s in app.selectbox
    ]
    text_areas = [t.label for t in app.text_area]
    assert "正文" in text_areas, text_areas


def test_策略页可以选这次用哪些资料(project):
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.sidebar.radio[0].set_value("② 策略工作台")
    app.run()
    _open(app, proj.id)
    assert not app.exception, [e.value for e in app.exception]
    picks = [m.label for m in app.multiselect]
    assert "这次用哪些资料" in picks, picks
    # 默认全选：不去动它时，勾的就是全部资料
    assert len(app.multiselect[0].value) == len(repo.list_sources(proj.id))
