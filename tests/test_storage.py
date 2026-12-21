"""存储层：库结构、枚举口径、级联删除。

这一组测的不是"能用"，而是"口径不会漂"：schema.sql 里的 CHECK 白名单必须和
`core/enums.py` 逐字一致——两处各写一份、慢慢走样，是这类项目最常见的隐性腐坏。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from core.enums import (
    Channel,
    EntityType,
    EventAction,
    ExportFormat,
    MessageStatus,
    RelationType,
    ReviewStatus,
)
from storage import database

SCHEMA = Path(__file__).resolve().parents[1] / "storage" / "schema.sql"


def _check_values(table: str, column: str) -> set[str]:
    text = SCHEMA.read_text(encoding="utf-8")
    block = text.split(f"CREATE TABLE IF NOT EXISTS {table} (", 1)[1].split(");", 1)[0]
    match = re.search(rf"{column}\s+TEXT[^,]*?CHECK \({column} IN \(([^)]*)\)\)", block, re.S)
    assert match, f"{table}.{column} 没有 CHECK 白名单"
    return {item.strip().strip("'") for item in match.group(1).split(",")}


def test_schema_creates_all_tables(repo):
    with database.read_conn(repo.db_path) as conn:
        tables = set(database.table_names(conn))
    assert set(database.TABLE_NAMES) <= tables


def test_enum_values_match_schema():
    assert _check_values("message", "channel") == {item.value for item in Channel}
    assert _check_values("message", "status") == {item.value for item in MessageStatus}
    assert _check_values("candidate_entity", "etype") == {item.value for item in EntityType}
    assert _check_values("graph_node", "etype") == {item.value for item in EntityType}
    assert _check_values("candidate_relation", "rtype") == {item.value for item in RelationType}
    assert _check_values("graph_edge", "rtype") == {item.value for item in RelationType}
    assert _check_values("candidate_entity", "review_status") == {
        item.value for item in ReviewStatus
    }
    assert _check_values("export_record", "export_format") == {
        item.value for item in ExportFormat
    }
    assert _check_values("review_event", "action") == {item.value for item in EventAction}


def test_message_roundtrip(repo, sample_message):
    loaded = repo.get_message(sample_message.id)
    assert loaded is not None
    assert loaded.title == "推进会纪要"
    assert loaded.channel is Channel.demo
    assert loaded.status is MessageStatus.imported
    assert len(repo.list_messages()) == 1


def test_message_title_falls_back_to_first_line(repo):
    from services.ingest_service import Draft, import_messages

    message = import_messages(repo, [Draft(text="第一行就是标题\n第二行是正文")])[0]
    assert message.title == "第一行就是标题"


def test_delete_message_cascades_candidates(repo, sample_message, llm):
    from services import extract_service

    extract_service.extract_message(repo, sample_message, llm)
    assert repo.list_entities(sample_message.id)
    repo.delete_message(sample_message.id)
    assert repo.list_entities(sample_message.id) == []
    assert repo.list_relations(sample_message.id) == []
    assert repo.list_issues(sample_message.id) == []


def test_schema_version_matches_code(repo):
    with database.read_conn(repo.db_path) as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    assert version == database.SCHEMA_VERSION == 3


def test_old_database_is_upgraded_in_place(tmp_path):
    """版本 1 的库（没有 attachment 表）打开后应该被补齐，而不是报"结构不完整"。"""
    db_path = tmp_path / "old.db"
    database.init_db(db_path)
    with database.write_tx(db_path) as conn:
        conn.execute("DROP TABLE attachment")
        conn.execute("PRAGMA user_version = 1")
    assert database.init_db(db_path) == database.SCHEMA_VERSION
    with database.read_conn(db_path) as conn:
        assert "attachment" in database.table_names(conn)


def test_missing_schema_file_fails_loudly(tmp_path, monkeypatch):
    from storage import database

    monkeypatch.setattr(database, "SCHEMA_PATH", tmp_path / "nope.sql")
    with pytest.raises(RuntimeError, match="建库脚本不见了"):
        database.init_db(tmp_path / "quiet.db")
