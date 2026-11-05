"""① 页新增的两个入口：图片读图、联网检索候选。

这层测的是"按钮接上了、状态存对了、入库类型记对了"，读图与检索的 HTTP 细节
在 `tests/test_vision_service.py` / `tests/test_search_service.py` 里各自验证。
"""

from __future__ import annotations

import hashlib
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
from tests.factories import make_project, make_source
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


def test_换一张图不会沿用上一张的编号标题与识别正文(project):
    """回归 U-01：读图面板的 widget key 必须带结果戳。

    之前 key 是全局常量（cf_image_sid/title/text），Streamlit 会复用上一张图的
    输入框状态：第二张图仍显示上一张的编号、标题和**识别正文**，跨项目还会把
    A 项目的内容入库到 B 项目。
    """
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)

    app.session_state["cf_image_result"] = {
        "project_id": proj.id,
        "stamp": "stamp-a",
        "filename": "价签A.png",
        "model": "vl",
        "latency_ms": 11,
        "text": "A 图的识别正文",
    }
    app.run()
    area = [t for t in app.text_area if "识别结果" in t.label][0]
    area.set_value("我在 A 图上改过的正文")
    app.run()

    app.session_state["cf_image_result"] = {
        "project_id": proj.id,
        "stamp": "stamp-b",
        "filename": "海报B.png",
        "model": "vl",
        "latency_ms": 22,
        "text": "B 图的识别正文",
    }
    app.run()
    assert not app.exception, [e.value for e in app.exception]

    area = [t for t in app.text_area if "识别结果" in t.label][0]
    assert area.value == "B 图的识别正文", "第二张图不能沿用上一张的识别正文"
    title = [t for t in app.text_input if t.label == "资料标题"][0]
    assert title.value == "海报B", "第二张图不能沿用上一张的标题"

    commit = [b for b in app.button if b.label == "确认入库"][0]
    commit.click().run()
    assert not app.exception, [e.value for e in app.exception]
    added = [s for s in repo.list_sources(proj.id) if s.source_type == "image_analysis"]
    assert len(added) == 1, [s.source_type for s in repo.list_sources(proj.id)]
    assert added[0].content == "B 图的识别正文"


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


def test_第二轮研究不会沿用第一轮改过的稿子(project, monkeypatch):
    """回归 U-03：研究面板的标题/正文 key 也要带结果戳，否则第二轮显示第一轮。"""
    from core.llm_io import ResearchBriefOut
    from services.research_service import ResearchResult

    repo, proj = project
    # 研究面板只在开启检索时渲染；这里只验"结果框换代"，不真的联网。
    monkeypatch.setenv("CREATORFLOW_SEARCH_PROVIDER", "deepseek")
    monkeypatch.setenv("CREATORFLOW_SEARCH_API_KEY", "sk-test-0123456789")

    def _result(question: str, summary: str) -> ResearchResult:
        return ResearchResult(
            question=question,
            queries=[question],
            docs=(),
            brief=ResearchBriefOut(summary=summary, key_points=[], caveats=[], used_ids=[]),
            provider="deepseek",
            elapsed_ms=1.0,
        )

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)

    app.session_state["cf_research_result"] = {
        "project_id": proj.id,
        "stamp": "round-1",
        "result": _result("第一轮问题", "第一轮总结"),
    }
    app.run()
    body = [t for t in app.text_area if t.label == "资料正文"][0]
    assert "第一轮总结" in body.value
    body.set_value("第一轮我改过的正文")
    app.run()

    app.session_state["cf_research_result"] = {
        "project_id": proj.id,
        "stamp": "round-2",
        "result": _result("第二轮问题", "第二轮总结"),
    }
    app.run()
    assert not app.exception, [e.value for e in app.exception]
    body = [t for t in app.text_area if t.label == "资料正文"][0]
    assert "第二轮总结" in body.value, "第二轮必须显示本轮结果"
    assert "第一轮我改过的正文" not in body.value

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


def test_策略页一条资料都不选时不给生成(project):
    """回归 U-05 重排：多选改成整行后，「一条没选」仍要挡住生成。"""
    repo, proj = project
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.sidebar.radio[0].set_value("② 策略工作台")
    app.run()
    _open(app, proj.id)
    app.multiselect[0].set_value([])
    app.run()
    assert not app.exception, [e.value for e in app.exception]
    assert any("至少要选一条资料" in str(w.value) for w in app.warning), [
        w.value for w in app.warning
    ]
    gen = [b for b in app.button if "生成" in str(b.label)]
    assert gen and gen[0].disabled, [(b.label, b.disabled) for b in app.button]


# ── 第 7 步：资料选择器、批量编号、候选勾选、跨项目 key ─────────────────
def test_两条同名资料改的是下拉里选中的那一条(project):
    """回归 U-08：按“编号 · 标题”文本反查会永远命中第一条同名资料。"""
    repo, proj = project
    repo.add_source(make_source(proj.id, "S7", title="同名资料", content="第一条正文"))
    repo.add_source(make_source(proj.id, "S8", title="同名资料", content="第二条正文"))

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)

    app.selectbox(key=f"cf_src_pick_id_{proj.id}").set_value("S8")
    app.run()
    app.text_area(key=f"cf_src_body_{proj.id}_S8").set_value("第二条正文（改过）")
    app.run()
    app.button(key=f"cf_src_save_{proj.id}_S8").click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert repo.get_source(proj.id, "S8").content == "第二条正文（改过）"
    assert repo.get_source(proj.id, "S7").content == "第一条正文"


def test_批量入库遇到空号不会中途撞号(project):
    """回归 U-09：S1、S3 已存在时批量入库两条，应得到 S2、S4，而不是 S2 撞 S3 后只入一条。"""
    repo, _ = project
    target = repo.create_project(make_project(name="编号有空洞的项目"))
    repo.add_source(make_source(target.id, "S1"))
    repo.add_source(make_source(target.id, "S3"))

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, target.id)
    app.session_state["cf_search_hits"] = {
        "project_id": target.id,
        "query": "琉璃 体验课",
        "hits": (
            SearchHit(title="候选一", url="https://example.com/a", snippet="甲"),
            SearchHit(title="候选二", url="https://example.com/b", snippet="乙"),
        ),
        "note": "",
        "latency_ms": 5,
    }
    app.run()

    checks = [c for c in app.checkbox if c.key and str(c.key).startswith("cf_hit_")]
    assert len(checks) == 2, [c.key for c in checks]
    for box in checks:
        box.set_value(True)
    app.run()
    app.button(key=f"cf_search_commit_{target.id}").click().run()

    assert not app.exception, [e.value for e in app.exception]
    ids = {s.source_id for s in repo.list_sources(target.id)}
    assert {"S1", "S2", "S3", "S4"} <= ids, ids


def test_换一批检索结果不继承上一批的勾选(project):
    """回归 U-10：候选勾选只按序号存，换关键词后新结果的同序号会沿用旧勾选。"""
    repo, proj = project
    hit = SearchHit(title="同一篇", url="https://example.com/same", snippet="摘要")

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open(app, proj.id)
    app.session_state["cf_search_hits"] = {
        "project_id": proj.id,
        "query": "第一次",
        "hits": (hit,),
        "note": "",
        "latency_ms": 3,
    }
    app.run()
    first_key = f"cf_hit_{proj.id}_" + hashlib.sha1(
        f"第一次|{hit.url}|0".encode("utf-8")
    ).hexdigest()[:10]
    app.checkbox(key=first_key).set_value(True)
    app.run()
    assert app.checkbox(key=first_key).value is True

    app.session_state["cf_search_hits"] = {
        "project_id": proj.id,
        "query": "第二次",
        "hits": (hit,),
        "note": "",
        "latency_ms": 3,
    }
    app.run()
    second_key = f"cf_hit_{proj.id}_" + hashlib.sha1(
        f"第二次|{hit.url}|0".encode("utf-8")
    ).hexdigest()[:10]
    assert app.checkbox(key=second_key).value is False

def test_检索标题与链接按字面量渲染不被当成_markdown() -> None:
    """审计 S-16：标题/链接来自第三方检索服务，含 [x](url) 时不能变真链接。"""
    from ui.project_page import _md

    assert _md("[点我](http://evil)") == r"\[点我\]\(http://evil\)"
    assert _md("a_b*c") == r"a\_b\*c"
    assert _md("普通标题 S1") == "普通标题 S1"
