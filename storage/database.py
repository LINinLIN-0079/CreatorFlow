"""SQLite 连接管理：一条原则——**显式事务，不靠自动提交**。

- `read_conn()`：只读查询，用完即关。
- `write_tx()`：`BEGIN IMMEDIATE` 开事务，异常回滚。"存一条关系 + 两条实体 + 问题清单"
  这类复合写入必须装在一个事务里，否则会出现"关系存了、实体没存"的半成品。
- `init_db()`：按 `storage/schema.sql` 建库，幂等（已建则只看 `user_version`）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 1
TABLE_NAMES = (
    "message",
    "extraction",
    "candidate_entity",
    "candidate_relation",
    "validation_issue",
    "graph_node",
    "graph_edge",
    "review_event",
    "export_record",
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """打开连接并设好 PRAGMA。调用方负责关闭。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def read_conn(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()


def init_db(db_path: Path | str) -> int:
    """建库并返回当前 `user_version`。已是最新版本时不做任何改动。"""
    conn = connect(db_path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= SCHEMA_VERSION:
            return version
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows]
