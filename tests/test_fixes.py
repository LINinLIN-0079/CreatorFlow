"""本轮优化的回归测试：每条用例对应审计报告里的一项。

这些断言刻意贴着"曾经错在哪"写：删掉任何一条，对应的 bug 都会重新露头，
而不只是覆盖率上的一个百分点。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from core.llm_io import EntityOut, ExtractOut, RelationOut
from core.validation import validate_extraction
from services import (
    export_service,
    graph_service,
    net_audit,
    preferences,
    redact_service,
    review_service,
    vision_service,
)
from services.errors import ServiceError
from services.llm_client import _retry_after_seconds, _strip_schema

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def extracted(repo, sample_message, llm):
    """与 tests/test_pipeline.py 同义：把样例消息过一遍 mock 提取。"""
    from services import extract_service

    return extract_service.extract_message(repo, sample_message, llm)


# ── 校验：短引文不该被当成「编引文」 ──────────────────────────────────


def test_short_evidence_is_kept_even_in_strict_mode():
    """「北京」不足 4 个字，以前被当成编造证据直接丢弃。"""
    payload = ExtractOut(entities=[EntityOut(name="北京", type="地点", evidence="北京")])
    draft = validate_extraction(payload, "这次会议在北京召开。", strict_quotes=True)
    assert [entity.name for entity in draft.entities] == ["北京"]
    assert not [issue for issue in draft.issues if issue.code.value == "quote_not_found"]


def test_long_fabricated_quote_is_still_dropped():
    """放宽的只是"太短核验不了"，不是"可以编"。"""
    payload = ExtractOut(
        entities=[EntityOut(name="门票价格", type="其他", evidence="门票每人80元")]
    )
    draft = validate_extraction(payload, "这次会议在北京召开。", strict_quotes=True)
    assert draft.entities == ()
    assert [issue.code.value for issue in draft.issues] == ["quote_not_found"]


def test_relations_with_short_evidence_survive_strict_mode():
    payload = ExtractOut(
        entities=[
            EntityOut(name="北京", type="地点", evidence="北京"),
            EntityOut(name="规划会", type="事件", evidence="规划会"),
        ],
        relations=[RelationOut(source="北京", target="规划会", type="举行", evidence="北京")],
    )
    draft = validate_extraction(payload, "这次会议在北京召开。", strict_quotes=True)
    assert len(draft.relations) == 1


# ── 导出：JSON 不再无条件带原文 ──────────────────────────────────────


def test_json_export_omits_raw_text_by_default(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    bundle = export_service.snapshot(repo)

    plain = export_service.build_json(bundle)
    full = export_service.build_json(bundle, include_full_sources=True)

    plain_messages = json.loads(plain)["messages"]
    full_messages = json.loads(full)["messages"]
    assert plain_messages and all("raw_text" not in item for item in plain_messages)
    assert any(item.get("raw_text") == sample_message.raw_text for item in full_messages)


def test_csv_cell_blocks_formula_injection():
    assert export_service._csv_cell("=cmd|'/c calc'!A1") == "'=cmd|'/c calc'!A1"
    assert export_service._csv_cell("+1") == "'+1"
    assert export_service._csv_cell("云水镇") == "云水镇"


# ── 脱敏：反查表还原不能被前缀吃掉 ──────────────────────────────────


def test_restore_handles_more_than_nine_tokens_of_one_kind():
    phones = " ".join(f"1380000{n:04d}" for n in range(11))
    redaction = redact_service.redact(phones)
    assert redaction.count == 11
    assert "〔手机号11〕" in redaction.text
    assert redact_service.restore(redaction.text, redaction.mapping) == phones


# ── 审核进度：关系也要算进去 ────────────────────────────────────────


def test_review_progress_counts_relations(repo, sample_message, extracted):
    progress = repo.message_review_progress()[sample_message.id]
    expected = len(extracted.entities) + len(extracted.relations)
    assert progress["total"] == expected
    assert progress["pending"] == expected

    review_service.approve_message(repo, sample_message.id)
    after = repo.message_review_progress()[sample_message.id]
    assert after["pending"] == 0
    assert after["approved"] == expected


# ── 存储：删消息要连图谱一起清，且留痕 ──────────────────────────────


def test_delete_message_clears_graph_and_writes_event(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    graph_service.rebuild(repo)
    assert repo.graph_counts()[0] > 0

    removed = repo.delete_message(sample_message.id)

    assert removed > 0
    assert repo.graph_counts() == (0, 0)
    assert repo.get_message(sample_message.id) is None
    events = repo.list_events(limit=5)
    assert any(event.target_type.value == "message" and event.action.value == "reset" for event in events)


# ── 图谱：重建走单事务，且能整体替换 ────────────────────────────────


def test_rebuild_replaces_graph_instead_of_appending(repo, sample_message, extracted):
    review_service.approve_message(repo, sample_message.id)
    first = graph_service.rebuild(repo)
    second = graph_service.rebuild(repo)
    assert first.node_count == second.node_count
    assert repo.graph_counts() == (second.node_count, second.edge_count)

    repo.replace_graph([], [])
    assert repo.graph_counts() == (0, 0)


# ── LLM：Retry-After、退避上限、结构化 schema ───────────────────────


def test_retry_after_accepts_seconds_and_http_date():
    assert _retry_after_seconds(httpx.Response(429, headers={"retry-after": "12"})) == 12.0
    assert _retry_after_seconds(httpx.Response(429, headers={"retry-after": "soon"})) is None
    assert _retry_after_seconds(httpx.Response(429)) is None
    dated = httpx.Response(429, headers={"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"})
    assert _retry_after_seconds(dated) == 0.0  # 早就过去了：不阻塞


def test_backoff_follows_retry_after_within_an_hour_cap(llm):
    assert llm._backoff(1, retry_after=12.0) == 12.0
    assert llm._backoff(1, retry_after=999.0) == 60.0
    # 没给 Retry-After 时仍走指数退避，且上限与设置区间（0–30）对齐
    assert 0.0 <= llm._backoff(6) <= 30.3


def test_stripped_schema_keeps_additional_properties():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": False,
        "title": "X",
    }
    kept = _strip_schema(schema)
    assert kept["additionalProperties"] is False
    assert "title" not in kept


# ── 图片转写：只留正文，表格与 Excel 对齐 ────────────────────────────


def test_clean_transcript_drops_model_summary_section():
    raw = (
        "**逐字转写如下（保留原有分行与顺序）：**\n\n"
        "晨雾计划群聊\n周叙\nv3 接口今天能联调吗？\n\n"
        "**图片说明：**这是一张聊天截图。\n"
        "**信息提取（人物、组织、项目）：**项目为「晨雾计划」；人物有周叙。\n"
    )
    cleaned = vision_service.clean_transcript(raw)
    assert "v3 接口今天能联调吗？" in cleaned
    assert "图片说明" not in cleaned
    assert "信息提取" not in cleaned
    assert "这是一张聊天截图" not in cleaned


def test_clean_transcript_prefers_wrapped_body():
    raw = "<transcript>\n日期 | 人物\n2026-11-20 | 林岚\n</transcript>\n\n图片说明：表格截图。"
    assert vision_service.clean_transcript(raw) == "日期\t人物\n2026-11-20\t林岚"


def test_clean_transcript_keeps_prose_with_pipe_outside_tables():
    raw = "他说「A|B」都要保留，这是一句普通的话。"
    assert vision_service.clean_transcript(raw) == raw


def test_clean_transcript_turns_markdown_table_into_tabs():
    raw = "| 日期 | 人物 |\n| --- | --- |\n| 2026-11-20 | 林岚 |"
    assert vision_service.clean_transcript(raw) == "日期\t人物\n2026-11-20\t林岚"


def test_clean_transcript_keeps_commas_inside_table_cells():
    raw = "2026-11-24 | 陈曦 | 确认开票信息，纳税人识别号待补 | 0"
    assert vision_service.clean_transcript(raw) == "2026-11-24\t陈曦\t确认开票信息，纳税人识别号待补\t0"


# ── 出网审计：回环地址的写法不止一种 ────────────────────────────────


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.2", "localhost", "localhost.", "::1", "[::1]", "::ffff:127.0.0.1", "0.0.0.0"]
)
def test_loopback_variants_count_as_local(host):
    assert net_audit.is_local_host(host) is True


@pytest.mark.parametrize("host", ["10.0.0.1", "api.deepseek.com", "192.168.1.5"])
def test_lan_and_public_hosts_are_not_local(host):
    assert net_audit.is_local_host(host) is False


# ── 界面：一键采纳不再因为提前写 widget key 而崩 ────────────────────


@pytest.fixture()
def review_app_env(tmp_path, monkeypatch):
    """两条待审消息 + mock 提取，让审核页有"下一条"可跳。"""
    from config.settings import load_settings
    from services.ingest_service import Draft, import_messages
    from services.llm_factory import build_llm
    from storage.repository import Repository

    for name in ("DB_PATH", "EXPORT_DIR", "LOG_DIR", "UPLOAD_DIR"):
        monkeypatch.setenv(f"CREATORFLOW_{name}", str(tmp_path / name.lower()))
    monkeypatch.setenv("CREATORFLOW_LLM_MODE", "mock")

    settings = load_settings(dotenv="")
    repository = Repository(settings.db_path)
    repository.init()
    client = build_llm(settings)
    from services import extract_service

    for index in range(2):
        message = import_messages(
            repository,
            [Draft(text=f"第{index}条：云水镇码头方案由青禾文旅提出。", title=f"纪要{index}")],
        )[0]
        extract_service.extract_message(repository, message, client)
    yield tmp_path


def test_bulk_approve_advances_without_widget_crash(review_app_env):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    app.query_params["page"] = "② 人工审核"
    app.run()
    assert not app.exception, app.exception

    before = app.session_state["cf_review_pick"]
    button = next(item for item in app.button if "本条一键采纳" in str(item.label))
    button.click().run()

    assert not app.exception, app.exception
    # 采纳成功、并且真的跳到了下一条（以前这里抛 StreamlitWidgetAlreadyInstantiatedError）
    assert app.session_state["cf_review_pick"] != before
    assert any("已采纳" in str(item.value) for item in list(app.success) + list(app.warning))


# ── 存储位置与导入原件 ─────────────────────────────────────────────────

def test_original_file_is_stored_and_deduped(repo, settings, sample_message):
    from services import storage_service

    payload = b"PK\x03\x04fake office bytes"
    first = storage_service.store_original(
        repo, settings, "会议纪要.xlsx", payload, sample_message.id
    )
    stored = storage_service.attachment_path(settings, first)
    assert stored.is_file() and stored.read_bytes() == payload
    assert first.sha256 and first.kind == "xlsx"
    assert first.stored_name.startswith(stored.parent.name + "/")

    # 同一份内容再导一次：不该多出一行、也不该多写一个文件
    again = storage_service.store_original(
        repo, settings, "会议纪要（副本）.xlsx", payload, sample_message.id
    )
    assert again.id == first.id
    assert len(repo.list_attachments(sample_message.id)) == 1


def test_attachment_is_removed_with_its_message(repo, settings, sample_message):
    from services import storage_service

    storage_service.store_original(repo, settings, "a.txt", b"hello", sample_message.id)
    assert repo.count_attachments() == 1
    repo.delete_message(sample_message.id)
    assert repo.count_attachments() == 0


def test_home_pointer_decides_data_dir(tmp_path, monkeypatch):
    from config import settings as settings_module

    monkeypatch.setattr(settings_module, "ROOT", tmp_path)
    assert settings_module.read_home_dir() is None

    target = tmp_path / "elsewhere"
    resolved = settings_module.set_data_dir(target)
    assert resolved == target
    assert settings_module.read_home_dir() == target

    # 指针文件写坏时只能当没设置，不能连带启动一起失败
    settings_module.home_file().write_text("{ not json", encoding="utf-8")
    assert settings_module.read_home_dir() is None


def test_migrate_data_copies_db_prefs_and_uploads(repo, settings, sample_message, tmp_path):
    from services import preferences, storage_service

    preferences.save(settings.data_dir, preferences.default_preferences())
    storage_service.store_original(repo, settings, "b.txt", b"payload", sample_message.id)

    new_dir = tmp_path / "moved"
    counts = storage_service.migrate_data(settings.data_dir, new_dir, db_name="test.db")

    assert counts["db"] == 1
    assert (new_dir / "test.db").is_file()
    assert (new_dir / "settings.json").is_file()
    moved = list((new_dir / "uploads").rglob("*.txt"))
    assert moved and moved[0].read_bytes() == b"payload"

    # 新库能直接打开，消息还在
    from storage.repository import Repository

    moved_repo = Repository(new_dir / "test.db")
    moved_repo.init()
    assert moved_repo.count_messages() == 1


def test_settings_data_tab_shows_storage_section(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CREATORFLOW_UPLOAD_DIR", str(tmp_path / "uploads"))

    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    app.query_params["page"] = "设置"
    app.session_state["cf_settings_section"] = "05 数据与关于"
    app.run()

    assert not app.exception, app.exception
    texts = [str(item.value) for item in list(app.markdown) + list(app.caption)]
    assert any("存储位置" in text for text in texts)
    assert any("数据目录" in text for text in texts)


def test_graph_payload_translates_current_model():
    """画布吃的是压短的字段名，Python 这边负责把模型翻过去。"""
    from core.enums import EntityType, RelationType
    from core.ids import new_id, utcnow
    from core.schemas import GraphEdge, GraphNode
    from ui import graph_motion

    now = utcnow()
    hub = GraphNode(
        id=new_id("node"), key="云海科技", name="云海科技", etype=EntityType.organization,
        description="外部合作方", aliases=["云海", "云海网络"], message_ids=["msg_a"],
        mention_count=3, created_at=now, updated_at=now,
    )
    people = [
        GraphNode(
            id=new_id("node"), key=f"人{i}", name=f"人{i}", etype=EntityType.person,
            description="", aliases=[], message_ids=["msg_a"], mention_count=1,
            created_at=now, updated_at=now,
        )
        for i in range(3)
    ]
    edges = [
        GraphEdge(
            id=new_id("edge"), from_node=person.id, to_node=hub.id,
            rtype=RelationType.participates, description="参与了项目", weight=0.5, support=2,
            created_at=now,
        )
        for person in people
    ]
    nodes = [hub, *people]
    positions = {node.id: (100.0 + i * 50, 200.0) for i, node in enumerate(nodes)}

    payload = graph_motion._payload(
        nodes, edges, positions, None, set(), edges, "type", {"msg_a": "云海科技周报"}, "name"
    )
    by_id = {item["id"]: item for item in payload["nodes"]}
    assert by_id[hub.id]["d"] == 3
    assert by_id[hub.id]["k"] == "organization"
    assert by_id[hub.id]["t"] == "云海科技"
    assert by_id[hub.id]["s"] == "organization"          # 按类型分簇时簇 key 就是类型
    assert by_id[hub.id]["desc"] == "外部合作方"
    assert by_id[hub.id]["al"].startswith("云海")
    # x/y 必须是坐标：档案的自定义字段放在 ext 里，键名撞上坐标会让整张图消失
    assert isinstance(by_id[hub.id]["x"], float)
    assert isinstance(by_id[hub.id]["y"], float)
    assert by_id[hub.id]["ext"] == {}

    with_extras = graph_motion._payload(
        nodes, edges, positions, None, set(), edges, "type",
        {"msg_a": "云海科技周报"}, "name", {hub.key: {"合同金额": "48 万"}},
    )["nodes"]
    decorated = {item["id"]: item for item in with_extras}[hub.id]
    assert isinstance(decorated["x"], float)
    assert decorated["ext"] == {"合同金额": "48 万"}

    kinds = {item["k"]: item for item in payload["kinds"]}
    assert kinds["organization"]["name"] == "组织"
    assert kinds["organization"]["paper"].startswith("#")   # 纸面与深空各一套色
    rels = {item["k"]: item for item in payload["rels"]}
    assert rels["participates"]["name"] == "参与"
    assert payload["edges"][0]["r"] == "participates"

    # 画布上的名字长度可控；没有分类的条目画成空心环
    long_node = GraphNode(
        id=new_id("node"), key="x" * 40, name="x" * 40, etype=EntityType.other,
        description="", aliases=[], message_ids=[], mention_count=1,
        created_at=now, updated_at=now,
    )
    clipped = graph_motion._payload(
        [long_node], [], {long_node.id: (0.0, 0.0)}, None, set(), [], "type", {}, "name"
    )["nodes"][0]
    assert len(clipped["l"]) <= 15 and clipped["l"].endswith("…")
    assert clipped["hollow"] is True


def test_canvas_click_uses_hit_test_not_event_target():
    """点球要能开详情面板；判定靠距离换算，不靠 click 事件的 target。

    上一版 SVG 用节点上的 click 监听 + 全画布清理，`setPointerCapture` 一介入，
    click 的 target 被改写成 <svg>，刚打开的面板立刻被自己关掉。canvas 没有 DOM 节点，
    只能按坐标命中 —— 顺手也就躲开了这类重定向。
    """
    from ui import graph_motion

    html = graph_motion._HTML
    assert "function pick2D(" in html and "function pick3D(" in html
    assert "if (moved < 6 && wasNode) openPanel(wasNode.id);" in html
    assert "if (moved < 6 && !wasNode) closePanel();" in html
    assert 'cv.addEventListener("pointercancel"' in html
    # 2D / 3D 两套读法都还在：这是这一版最该保留的东西
    assert "function layout3D(" in html and "THEMES.space" in html


# ── 图谱：六类成点、档案覆盖、变更集、版本 ──────────────────────────────


def _seed_graph(repo, *, names):
    """造一条消息 + 一次提取 + 一批「已采纳」实体，返回 (实体列表, 抽取)。

    names 是 [(名字, EntityType), ...]；关系不在这个帮助函数里造，
    需要边的用例自己补一条。
    """
    from collections.abc import Sequence

    from core.enums import Channel, MessageStatus, ReviewStatus
    from core.ids import new_id, utcnow
    from core.schemas import CandidateEntity, Extraction, Message

    message = Message(
        id=new_id("message"),
        title="图谱测试消息",
        channel=Channel.paste,
        raw_text="云海科技由周叙负责，合同金额 48 万，下周签。",
        status=MessageStatus.extracted,
        created_at=utcnow(),
    )
    repo.add_message(message)
    extraction = Extraction(
        id=new_id("extraction"),
        message_id=message.id,
        model_name="mock",
        llm_mode="mock",
        prompt_version="1",
        entity_count=len(names),
        relation_count=0,
        status="ok",
        error="",
        summary="",
        attempts=1,
        latency_ms=1,
        created_at=utcnow(),
    )
    repo.add_extraction(extraction)
    entities = [
        CandidateEntity(
            id=new_id("entity"),
            extraction_id=extraction.id,
            message_id=message.id,
            seq=index + 1,
            name=name,
            etype=etype,
            aliases=[],
            description=f"{name}的说明",
            evidence="云海科技由周叙负责",
            confidence=0.9,
            review_status=ReviewStatus.approved,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        for index, (name, etype) in enumerate(names)
    ]
    assert isinstance(entities, Sequence)
    repo.add_candidates(entities, [])
    return entities


def test_attribute_entities_do_not_become_nodes(repo):
    """时间、数量、其他是属性：留在候选里当原始证据，但不单独成点。"""
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[
            ("云海科技", EntityType.organization),
            ("周叙", EntityType.person),
            ("下周", EntityType.time),
            ("48万", EntityType.quantity),
        ],
    )
    plan = graph_service.preview(repo)
    assert sorted(node.name for node in plan.nodes) == ["云海科技", "周叙"]
    assert all(node.etype.value in {"person", "organization", "place", "event", "concept", "object"}
               for node in plan.nodes)


def test_node_profile_survives_rebuild(repo):
    """档案是覆盖层：重建会按模型结果重算，但用户填过的字段必须留住。"""
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    node = next(item for item in repo.list_nodes() if item.name == "云海科技")

    graph_service.save_profile(
        repo,
        node_key=node.key,
        name="云海科技（正式名）",
        description="外部合作方",
        extras={"合同金额": "48 万"},
    )
    explicit = graph_service.rebuild(repo)
    renamed = [item for item in explicit.nodes if item.name == "云海科技（正式名）"]
    assert renamed, "档案里的名字没有盖到重建结果上"
    assert renamed[0].description == "外部合作方"
    profile = repo.get_profile(node.key)
    assert profile is not None and profile.extras == {"合同金额": "48 万"}

    # 清掉手改之后，重建回到模型给的名字
    graph_service.clear_profile(repo, node.key)
    graph_service.rebuild(repo)
    assert any(item.name == "云海科技" for item in repo.list_nodes())


def test_diff_only_writes_selected(repo):
    """变更集只写勾中的条目：没勾的那个节点必须一个字节都不动。"""
    from core.enums import EntityType

    entities = _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    current = graph_service.load(repo)

    # 新采纳一条以前没进图的实体
    extra = _seed_graph(repo, names=[("年度框架协议", EntityType.object)])[0]
    plan = graph_service.preview(repo)
    changes = graph_service.diff(current, plan)
    assert [(change.kind, change.node.name) for change in changes.nodes] == [
        ("new", "年度框架协议")
    ]

    nothing = graph_service.apply_diff(repo, changes, node_ids=set(), edge_ids=set())
    assert nothing["nodes"] == 0
    assert {node.name for node in repo.list_nodes()} == {"云海科技", "周叙"}

    applied = graph_service.apply_diff(
        repo, changes, node_ids={change.node.id for change in changes.nodes}
    )
    assert applied["nodes"] == 1
    assert "年度框架协议" in {node.name for node in repo.list_nodes()}
    assert len(repo.list_nodes()) == 3
    assert extra.name == "年度框架协议"
    assert entities  # 前一批实体仍在库里，没有被整体替换


def test_version_snapshot_can_be_restored(repo):
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    before = repo.graph_counts()
    version = graph_service.snapshot(repo, "v1.0", "测试快照")

    repo.clear_graph()
    assert repo.graph_counts() == (0, 0)

    nodes, edges = graph_service.restore(repo, version.id)
    assert (nodes, edges) == before
    assert repo.graph_counts() == before
    assert [item.label for item in repo.list_versions()] == ["v1.0"]


def test_profile_rejects_attribute_type():
    """档案里不能把节点改成「时间」——那会把属性重新推回图上。"""
    from pydantic import ValidationError

    from core.enums import EntityType
    from core.ids import utcnow
    from core.schemas import NodeProfile

    with pytest.raises(ValidationError):
        NodeProfile(node_key="云海科技", etype=EntityType.time, updated_at=utcnow())


# ── 生成图谱：按勾选写、其余不动 ────────────────────────────────────────


def test_rebuild_selected_drops_what_is_not_checked(repo):
    """「按勾选生成」= 勾中的就是整张图，没勾的从图上移走。"""
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[
            ("云海科技", EntityType.organization),
            ("周叙", EntityType.person),
            ("年度框架协议", EntityType.object),
        ],
    )
    graph_service.rebuild(repo)
    assert repo.graph_counts() == (3, 0)

    result = graph_service.rebuild_selected(repo, ["云海科技"])
    assert result.node_count == 1
    assert {node.name for node in repo.list_nodes()} == {"云海科技"}


def test_rebuild_selected_keeps_profile_of_survivors(repo):
    """移走的是图上的点，不是档案：同一个实体再勾回来，手改的名字还在。"""
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    graph_service.save_profile(
        repo, node_key="云海科技", name="云海科技（甲方）", etype=None,
        description="", aliases=None, extras={},
    )
    assert "云海科技（甲方）" in {node.name for node in repo.list_nodes()}

    graph_service.rebuild_selected(repo, ["周叙"])
    assert {node.name for node in repo.list_nodes()} == {"周叙"}

    graph_service.rebuild_selected(repo, ["云海科技", "周叙"])
    assert "云海科技（甲方）" in {node.name for node in repo.list_nodes()}


def test_build_selected_keeps_the_rest_of_the_graph(repo):
    """只生成勾中的实体：图上原有的点与边不能被推平。"""
    from core.enums import EntityType

    _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    assert repo.graph_counts() == (2, 0)

    _seed_graph(
        repo,
        names=[("年度框架协议", EntityType.object), ("王岚", EntityType.person)],
    )
    result = graph_service.build_selected(repo, ["年度框架协议"])

    assert result.node_count == 1
    names = {node.name for node in repo.list_nodes()}
    assert names == {"云海科技", "周叙", "年度框架协议"}   # 前两个还在


def test_build_selected_survives_second_round(repo):
    """同一个名字再生成一次：更新那一个，不会变成两个。"""
    from core.enums import EntityType

    _seed_graph(repo, names=[("云海科技", EntityType.organization)])
    graph_service.build_selected(repo, ["云海科技"])
    graph_service.build_selected(repo, ["云海科技"])
    assert repo.graph_counts()[0] == 1


def test_build_selected_rejects_empty_and_attributes(repo):
    from core.enums import EntityType

    with pytest.raises(ServiceError):
        graph_service.build_selected(repo, [])

    _seed_graph(repo, names=[("下周", EntityType.time)])
    with pytest.raises(ServiceError):
        graph_service.build_selected(repo, ["下周"])


# ── 导出：按版本导、跟随图谱名 ──────────────────────────────────────────


def test_export_a_version_uses_that_snapshot_and_the_graph_name(repo, settings):
    from core.enums import EntityType, ExportFormat

    _seed_graph(
        repo,
        names=[("云海科技", EntityType.organization), ("周叙", EntityType.person)],
    )
    graph_service.rebuild(repo)
    version = graph_service.snapshot(repo, "v1.0", "两节点那版")

    _seed_graph(repo, names=[("年度框架协议", EntityType.object)])
    graph_service.build_selected(repo, ["年度框架协议"])
    assert repo.graph_counts()[0] == 3

    records = export_service.export_formats(
        repo, settings, [ExportFormat.markdown], version_id=version.id, title="雾港图谱"
    )
    text = Path(records[0].file_path).read_text(encoding="utf-8")
    assert text.startswith("# 雾港图谱")
    assert "年度框架协议" not in text                     # 导的是那一版，不是现在
    assert Path(records[0].file_path).name.startswith("雾港图谱-")


def test_export_a_missing_version_fails_loudly(repo, settings):
    from core.enums import ExportFormat

    with pytest.raises(ServiceError):
        export_service.export_formats(
            repo, settings, [ExportFormat.markdown], version_id="ver_0000000000000000"
        )


def test_graph_name_preference_is_normalized(tmp_path):
    prefs = preferences.update(tmp_path, graph_name="  雾港图谱  ")
    assert prefs.graph_name == "雾港图谱"

    trimmed = preferences.update(tmp_path, graph_name="名" * 40)
    assert len(trimmed.graph_name) == 30

    back = preferences.update(tmp_path, graph_name="   ")
    assert back.graph_name == preferences.Preferences.graph_name


def test_panel_description_starts_collapsed():
    """长说明默认折一行，点「展开」才给全文——面板不该被一段说明撑满。"""
    from ui import graph_motion

    html = graph_motion._HTML
    assert "DESC_CHARS" in html
    assert 'class=\\"pdesc\\"' in html or 'class="pdesc"' in html
    assert 'class="dmore"' in html
    assert "收起" in html and "展开" in html
