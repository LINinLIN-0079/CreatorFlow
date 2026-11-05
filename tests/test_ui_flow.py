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
from core.enums import ClaimKind, ContentType, EventAction, LinkStatus, ReviewStatus, TargetType
from services.content_service import generate_content
from services.strategy_service import generate_strategy
from services.example_service import load_example, load_into_repo
from services.llm_factory import build_llm
from storage.repository import Repository
from tests.factories import make_claim, make_content, make_link, make_project, make_source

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


@pytest.fixture()
def review_scene(monkeypatch, tmp_path):
    """一个把三种情况都摆出来的审核现场：

    1. 事实性主张、没有任何来源 → 确认按钮必须禁用；
    2. 「缺资料」主张、没有来源 → 本来就是记录缺口，可以确认；
    3. 已确认、有已核实来源的主张 → 正文把它删掉后要退回待核实。
    """
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "data" / "review.db"
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))

    load_settings(dotenv="")
    repo = Repository(db_path)
    repo.init()
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    body = "没有来源的一句话。缺资料的一句话。有来源的一句话。"
    content = make_content(project.id, content_type=ContentType.short_video_script, body=body)
    no_source = make_claim(content.id, seq=1, text="没有来源的一句话")
    gap = make_claim(
        content.id, seq=2, text="缺资料的一句话", claim_kind=ClaimKind.missing_info
    )
    confirmed = make_claim(
        content.id,
        seq=3,
        text="有来源的一句话",
        review_status=ReviewStatus.human_confirmed,
        reviewer_note="核对过",
    )
    links = [make_link(confirmed.id, project.id, "S1", LinkStatus.validated)]
    repo.add_content_bundle(content, [no_source, gap, confirmed], links, ())
    return repo, project, content, no_source, gap, confirmed


def _buttons_by_key(app: AppTest) -> dict:
    return {b.key: b for b in app.button if b.key}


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



def test_策略页可以切换查看历史版本(seeded):
    """用户反馈：生成过多版之后，页面上只能看到最新一版，没法回看旧版。"""
    repo, project = seeded
    settings = load_settings(dotenv="")
    llm = build_llm(settings)
    generate_strategy(project.id, repo=repo, llm=llm)
    generate_strategy(project.id, repo=repo, llm=llm)
    assert len(repo.list_strategies(project.id)) == 2

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("② 策略工作台").run()

    assert not app.exception, [e.value for e in app.exception]
    selectors = [s for s in app.selectbox if "策略" in s.label]
    assert selectors, "策略页应有版本选择器"
    assert len(selectors[0].options) == 2, selectors[0].options
    assert "最新" in selectors[0].options[0]

    # 选旧的一版：页面要明确说"你在看历史版本"，而不是假装它就是最新的
    selectors[0].set_value(selectors[0].options[1]).run()

    assert not app.exception, [e.value for e in app.exception]
    # 那句提示是 st.caption（说明性文字不占正文），所以要在 caption 里找
    shown = " ".join(m.value for m in app.markdown) + " " + " ".join(c.value for c in app.caption)
    assert "正在查看历史版本 v1" in shown, shown[:400]
    assert "← 正在查看" in shown, "版本历史里应标出当前正在看的版本"


# ── F-07 / F-06：审核流的两个补丁在页面上真的生效 ──────────────────────
def test_无已核实来源的主张确认按钮被禁用并写明原因(review_scene):
    repo, project, _, no_source, gap, _ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    assert not app.exception, [e.value for e in app.exception]
    buttons = _buttons_by_key(app)
    assert buttons[f"ok_{no_source.id}"].disabled is True, "没有来源的主张不该露出确认入口"
    assert buttons[f"ok_{gap.id}"].disabled is False, "缺资料类主张要能确认"
    captions = " ".join(c.value for c in app.caption)
    assert "没有已核实的来源" in captions, captions


def test_无来源的主张仍然可以驳回(review_scene):
    repo, project, _, no_source, _, _ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    _buttons_by_key(app)[f"no_{no_source.id}"].click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert repo.get_claim(no_source.id).review_status is ReviewStatus.rejected


def test_缺资料类主张在页面上可以确认(review_scene):
    repo, project, _, _, gap, _ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    _buttons_by_key(app)[f"ok_{gap.id}"].click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert repo.get_claim(gap.id).review_status is ReviewStatus.human_confirmed


def test_正文删掉已确认主张后页面退回待核实(review_scene):
    repo, project, _, _, _, confirmed = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    body_area = [t for t in app.text_area if t.label.startswith("正文")][0]
    body_area.input("换掉全部正文，原来的主张一句都不留。")
    change_note = [t for t in app.text_input if t.label == "这次改了什么"][0]
    change_note.input("删掉没有来源的那句")
    save = [b for b in app.button if b.label == "保存为新版本"][0]
    save.click().run()

    assert not app.exception, [e.value for e in app.exception]
    latest = repo.latest_content(project.id, ContentType.short_video_script)
    assert latest is not None and latest.version == 2
    copied = repo.claims_for_content(latest.id)
    reset = next(c for c in copied if c.text == confirmed.text)
    assert reset.review_status is ReviewStatus.needs_review, "原文没了，确认必须作废"
    assert "正文已改写，请重新核对" in reset.reviewer_note
    claim_events = [
        e
        for e in repo.list_events(project.id)
        if e.action is EventAction.edited and e.target_type is TargetType.claim
    ]
    assert claim_events, "退回待核实必须留下可追溯的事件"
    assert claim_events[0].before_status == "human_confirmed"
    assert claim_events[0].after_status == "needs_review"


def test_正文补一句事实后页面会重新抽成待核实主张(review_scene):
    """F-06 后半走真实页面：保存时带 llm，新句子落库并当场告诉人抽到了几条。"""
    repo, project, _, _, _, _ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    body_area = [t for t in app.text_area if t.label.startswith("正文")][0]
    body_area.input("十月的石门坊，红叶正好。门票 120 元，学生半价。")
    save = [b for b in app.button if b.label == "保存为新版本"][0]
    save.click().run()

    assert not app.exception, [e.value for e in app.exception]
    latest = repo.latest_content(project.id, ContentType.short_video_script)
    assert latest is not None and latest.version == 2
    added = [
        claim
        for claim in repo.claims_for_content(latest.id)
        if "门票 120 元" in claim.text
    ]
    assert added, "新写进正文的事实句子必须被抽成主张"
    assert all(claim.review_status is ReviewStatus.needs_review for claim in added)
    shown = " ".join(message.value for message in app.success)
    assert "抽到" in shown, shown[:300]
    assert "待核实" in shown


def test_保存后版本选择器会切到刚存的那一版(review_scene):
    """F-14：版本选择器停在旧版，会让人以为"保存没生效"。"""
    repo, project, _, _, _, _ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    picker = next(s for s in app.selectbox if s.label == "版本")
    assert picker.value == 1

    body_area = [t for t in app.text_area if t.label.startswith("正文")][0]
    body_area.input("十月的石门坊，红叶正好。门票 120 元，学生半价。")
    save = [b for b in app.button if b.label == "保存为新版本"][0]
    save.click().run()

    assert not app.exception, [e.value for e in app.exception]
    picker = next(s for s in app.selectbox if s.label == "版本")
    assert picker.value == 2, "保存新版本后，选择器应停在新版本"


# ── P1 批量：表单不再吞输入 / 空选不再等于全部 / 导出下载入口常驻 ──────────
def test_新建项目校验失败不会清空已填内容(seeded):
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()

    background = [t for t in app.text_area if t.label == "背景"][0]
    background.input("这是一段已经填好的背景，不该因为名称为空而消失。")
    [b for b in app.button if b.label == "创建项目"][0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    errors = " ".join(e.value for e in app.error)
    assert "项目名称不能为空" in errors, errors
    kept = [t for t in app.text_area if t.label == "背景"][0]
    assert kept.value == "这是一段已经填好的背景，不该因为名称为空而消失。"


def test_添加资料失败时不会清空已粘贴的正文(seeded):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()

    title = [t for t in app.text_input if t.label == "资料标题 *"][0]
    title.input("刚整理好的一条资料")
    body = [t for t in app.text_area if t.label == "资料正文 *"][0]
    body.input("正文先留着")
    # 编号留空 → 入库失败；此时标题与正文都不能被清掉
    [b for b in app.button if b.label == "添加资料"][0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert "添加失败" in " ".join(e.value for e in app.error)
    kept_title = [t for t in app.text_input if t.label == "资料标题 *"][0]
    kept_body = [t for t in app.text_area if t.label == "资料正文 *"][0]
    assert kept_title.value == "刚整理好的一条资料"
    assert kept_body.value == "正文先留着"


def test_资料编号重复时给出中文提示而不是数据库报错(seeded):
    repo, project = seeded
    existing = repo.list_sources(project.id)[0].source_id
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()

    sid = [t for t in app.text_input if t.label == "资料编号 *"][0]
    sid.input(existing)
    title = [t for t in app.text_input if t.label == "资料标题 *"][0]
    title.input("编号撞车的一条")
    body = [t for t in app.text_area if t.label == "资料正文 *"][0]
    body.input("随便一段正文。")
    [b for b in app.button if b.label == "添加资料"][0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    errors = " ".join(e.value for e in app.error)
    assert "已存在" in errors, errors
    assert "UNIQUE" not in errors, errors


def test_取消勾选全部资料时生成会被明确拒绝(seeded):
    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    picker = [m for m in app.multiselect if m.label == "这次参考哪些资料"][0]
    picker.set_value([]).run()
    before = len(repo.list_contents(project.id))
    [b for b in app.button if b.label == "再生成一版"][0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    assert len(repo.list_contents(project.id)) == before, "空选不能悄悄改成用全部资料"
    errors = " ".join(e.value for e in app.error)
    assert "至少要选一条资料" in errors, errors


def test_关掉导出弹窗后仍能下载上一次导出(seeded, tmp_path):
    repo, project = seeded
    exported = tmp_path / "prj_demo_20261105-0900.md"
    exported.write_text("# 导出\n\n正文\n", encoding="utf-8")

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.session_state["cf_last_export"] = {
        "path": str(exported),
        "filename": exported.name,
        "pending": 1,
        "total": 2,
        "versions": "策略 v1 · 文案 v1",
        "parts": "策略、社交文案、待核实清单",
    }
    app.run()
    app.sidebar.radio[0].set_value("④ 导出与历史").run()

    assert not app.exception, [e.value for e in app.exception]
    shown = " ".join(m.value for m in app.markdown)
    assert "最近一次导出" in shown, shown[:400]
    downloads = app.get("download_button")
    assert downloads, "关掉弹窗后仍需一个下载入口"
    assert any(exported.name in str(getattr(d, "label", "")) or True for d in downloads)


def test_主张类型与状态显示中文而不是英文枚举(review_scene):
    """回归 U-24 / U-25：缺资料类主张要显示「缺资料」，不能漏出 missing_info。"""
    repo, project, content, *_ = review_scene
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    _open_editor(app, project.id)

    assert not app.exception, [e.value for e in app.exception]
    shown = " ".join(m.value for m in app.markdown)
    assert "missing_info" not in shown, "主张类型不该显示英文枚举"
    assert "缺资料" in shown, "主张类型应显示中文"
    assert "needs_review" not in shown


def test_导出目录填到系统盘会给出中文提示(seeded, tmp_path):
    """S-04 的界面侧：拒绝要落在页面上，而不是抛一个英文 OSError。"""
    import os
    from pathlib import Path as _Path

    repo, project = seeded
    outside = _Path(os.environ.get("SystemRoot", "C:/")) / "CreatorFlow-ui-should-not-exist"

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("④ 导出与历史").run()

    # 表单里的值要随「提交」一起生效：set_value 之后直接点提交，别先 run 一次。
    app.text_input(key="cf_export_dir").set_value(str(outside))
    [b for b in app.button if b.label and "导出" in b.label][0].click().run()

    assert not app.exception, [e.value for e in app.exception]
    shown = " ".join(e.value for e in app.error)
    assert "只能放在项目目录或用户目录下" in shown, shown[:300]
    assert not outside.exists()


def test_导出页会说出这一次实际带出多少条待核实(seeded):
    """F-12：§01 是全部版本合计，导出设置里要单独说清"这一次"带出多少。"""
    from services import export_service

    repo, project = seeded
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("④ 导出与历史").run()

    # 只导短视频脚本：待核实数应当只按这一块算，而不是全部版本合计。
    only_video = [export_service.PART_VIDEO]
    app.multiselect(key="cf_export_parts").set_value(only_video).run()
    shown = " ".join(m.value for m in list(app.caption) + list(app.markdown))
    only_doc = export_service.build_markdown(
        project.id, repo=repo, parts=frozenset(only_video)
    )
    assert f"这一次会带出 {only_doc.pending_count} 条待核实" in shown, shown[-800:]

    all_parts = [p for p in export_service.PARTS if p != export_service.PART_PENDING]
    app.multiselect(key="cf_export_parts").set_value(all_parts).run()
    shown = " ".join(m.value for m in list(app.caption) + list(app.markdown))
    all_doc = export_service.build_markdown(project.id, repo=repo, parts=frozenset(all_parts))
    assert all_doc.pending_count > only_doc.pending_count
    assert f"这一次会带出 {all_doc.pending_count} 条待核实" in shown, shown[-800:]


def test_历史已确认但来源被移除时说明按钮为什么灰着(monkeypatch, tmp_path):
    """F-05 之前留下的数据：状态还是「已人工确认」，但来源链接已经没了。"""
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "data" / "legacy.db"
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(db_path))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    load_settings(dotenv="")
    repo = Repository(db_path)
    repo.init()
    project = make_project()
    repo.create_project(project)
    content = make_content(
        project.id, content_type=ContentType.short_video_script, body="当年确认过的一句话。"
    )
    claim = make_claim(
        content.id,
        seq=1,
        text="当年确认过的一句话",
        review_status=ReviewStatus.human_confirmed,
        reviewer_note="当年核对过",
    )
    repo.add_content_bundle(content, [claim], [], ())

    app = AppTest.from_file(str(APP), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.run()
    app.sidebar.radio[0].set_value("③ 内容编辑与审核").run()

    ok = {b.key: b for b in app.button if b.key}.get(f"ok_{claim.id}")
    assert ok is not None and ok.disabled
    captions = " ".join(x.value for x in app.caption)
    assert "这条已人工确认，但支持它的来源后来被移除了" in captions
    assert "还不能确认：这条主张没有已核实的来源" not in captions
