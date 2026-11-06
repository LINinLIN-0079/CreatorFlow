"""SQLite 连接管理：一条原则——**显式事务，不靠自动提交**。

- `read_conn()`：只读查询，用完即关。
- `write_tx()`：`BEGIN IMMEDIATE` 开事务，异常回滚。P2 起所有"写一版内容 + 若干
  主张 + 关联 + 问题"的复合写入都必须装在这一个事务里，保证不会出现
  "内容存了、主张没存"的半成品。
- `init_db()`：按 `storage/schema.sql` 建库，幂等（已建则只看 `user_version`）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_VERSION = 6
TABLE_NAMES = (
    "project",
    "source_document",
    "prompt_run",
    "strategy_draft",
    "content_draft",
    "claim",
    "claim_source",
    "validation_issue",
    "review_event",
    "export_record",
    "info_node",
    "info_edge",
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
        if version == 1:
            # 老库只差 source_document 的 CHECK（新增 image_analysis / web_search）。
            # 单独升级而不是重跑 schema.sql：`CREATE TABLE IF NOT EXISTS` 不会改已存在的表。
            _migrate_v1_to_v2(conn)
            version = 2
        if version == 2:
            # 再往后只差 content_draft 的 CHECK（新增 video_copy）。
            _migrate_v2_to_v3(conn)
            version = 3
        if version == 3:
            # v4 只给 export_record 加一列：口播文案也有自己的版本号，
            # 否则"导出时选了口播 v2"这件事就记不住。
            _migrate_v3_to_v4(conn)
            version = 4
        if version == 4:
            # v5 加信息图谱两张表：已人工确认的说法 + 它们之间的连接。
            _migrate_v4_to_v5(conn)
            version = 5
        if version == 5:
            # v6 给图谱的点加一列向量（语义检索用；没开语义就一直是 NULL）。
            _migrate_v5_to_v6(conn)
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _table_ddl(table: str, new_name: str) -> str:
    """从 schema.sql 里抠出某张表的建表语句，并把表名换掉。

    这样迁移用的新表结构与正式 schema 永远一致，不会各写一份而漂移。
    """
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    marker = f"CREATE TABLE {table} ("
    start = text.index(marker)
    depth = 0
    end = -1
    index = start + len(marker) - 1  # 指向那个 "("
    while index < len(text):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                end = text.index(";", index) + 1
                break
        index += 1
    if end < 0:  # pragma: no cover - schema.sql 结构损坏才会走到
        raise RuntimeError(f"schema.sql 里找不到完整的 {table} 建表语句")
    return text[start:end].replace(marker, f"CREATE TABLE {new_name} (", 1)


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """重建 source_document 表以放宽 CHECK，并保留全部已有资料。

    SQLite 改不了 CHECK 约束，只能"建新表 → 搬数据 → 换名"。
    期间 foreign_keys 必须关掉（否则 DROP 会被 claim_source 的外键拦住），
    搬完再用 `PRAGMA foreign_key_check` 复核一遍，有孤儿就整体回滚。
    """
    columns = "project_id, source_id, title, content, source_type, is_demo_data, created_at"
    temp = "source_document_migrating"
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"DROP TABLE IF EXISTS {temp}")
        conn.execute(_table_ddl("source_document", temp))
        conn.execute(
            f"INSERT INTO {temp} ({columns}) SELECT {columns} FROM source_document"
        )
        conn.execute("DROP TABLE source_document")
        conn.execute(f"ALTER TABLE {temp} RENAME TO source_document")
        conn.execute("PRAGMA user_version = 2")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    broken = conn.execute("PRAGMA foreign_key_check").fetchall()
    if broken:  # pragma: no cover - 正常数据不会走到
        raise RuntimeError(f"迁移后发现 {len(broken)} 条外键失配，请从备份恢复数据库")


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows]


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """重建 content_draft 表以放宽 content_type 的 CHECK（新增视频文案）。

    和 v1→v2 同一套路：SQLite 改不了 CHECK，只能建新表搬数据。
    注意 `claim.content_id` 是 ON DELETE CASCADE 指向 content_draft——所以
    foreign_keys 必须关掉再 DROP，否则一删表所有主张都被级联清掉。
    搬完用 `PRAGMA foreign_key_check` 复核，有孤儿整体回滚。
    """
    columns = (
        "id, project_id, version, content_type, title, body, structured_sections, "
        "strategy_id, prompt_run_id, created_at"
    )
    temp = "content_draft_migrating"
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"DROP TABLE IF EXISTS {temp}")
        conn.execute(_table_ddl("content_draft", temp))
        conn.execute(
            f"INSERT INTO {temp} ({columns}) SELECT {columns} FROM content_draft"
        )
        conn.execute("DROP TABLE content_draft")
        conn.execute(f"ALTER TABLE {temp} RENAME TO content_draft")
        conn.execute("PRAGMA user_version = 3")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    orphans = conn.execute("PRAGMA foreign_key_check").fetchall()
    if orphans:  # pragma: no cover - 只有数据本身坏了才会走到
        raise RuntimeError(f"迁移后存在悬空外键，已中止：{orphans[:3]}")


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """给 export_record 加 `copy_version`（口播文案版本）。

    用 ALTER TABLE 而不是重建：这一列只增不改，老记录留 NULL 表示"当时没有口播稿"，
    重建反而要搬 10 列并冒级联删除的风险（v2→v3 那次就吃过 claim 被级联的教训）。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(export_record)")}
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        if "copy_version" not in columns:
            conn.execute("ALTER TABLE export_record ADD COLUMN copy_version INTEGER")
        conn.execute("PRAGMA user_version = 4")
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"迁移后发现外键损坏：{broken[:3]}")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """v6：info_node 加 embedding 列（float32 打包成 BLOB，可为空）。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(info_node)")}
        if "embedding" not in columns:
            conn.execute("ALTER TABLE info_node ADD COLUMN embedding BLOB")
        conn.execute("PRAGMA user_version = 6")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """v5：加信息图谱两张表（info_node / info_edge）。

    只建新表、不动老表：图谱是从 claim 派生的视图，老数据不需要改写。
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executescript(_GRAPH_DDL)
        conn.execute("PRAGMA user_version = 5")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


_GRAPH_DDL = """
CREATE TABLE IF NOT EXISTS info_node (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  claim_id TEXT REFERENCES claim(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL CHECK (length(trim(text)) > 0),
  kind TEXT NOT NULL DEFAULT 'factual'
    CHECK (kind IN ('factual', 'inference', 'missing_info')),
  hit_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (project_id, claim_id)
);

CREATE TABLE IF NOT EXISTS info_edge (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES project(id) ON DELETE CASCADE,
  from_node TEXT NOT NULL REFERENCES info_node(id) ON DELETE CASCADE,
  to_node TEXT NOT NULL REFERENCES info_node(id) ON DELETE CASCADE,
  relation TEXT NOT NULL DEFAULT 'related'
    CHECK (relation IN ('same_source', 'related', 'supports', 'conflicts', 'extends')),
  weight REAL NOT NULL DEFAULT 0.5 CHECK (weight >= 0 AND weight <= 1),
  origin TEXT NOT NULL DEFAULT 'rule'
    CHECK (origin IN ('rule', 'model')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  UNIQUE (project_id, from_node, to_node, relation)
);

CREATE INDEX IF NOT EXISTS idx_info_node_project ON info_node(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_info_edge_project ON info_edge(project_id, from_node);
"""
