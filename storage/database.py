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
SCHEMA_VERSION = 3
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
    "attachment",
    "node_profile",
    "graph_version",
)

# 老库升级路径：target 版本 → 一组语句。必须幂等（IF NOT EXISTS），
# 因为升级失败后用户会再启动一次，我们不希望它卡在同一处。
_MIGRATIONS: dict[int, tuple[str, ...]] = {
    2: (
        """CREATE TABLE IF NOT EXISTS attachment (
  id           TEXT PRIMARY KEY,
  message_id   TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  filename     TEXT NOT NULL,
  stored_name  TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  size_bytes   INTEGER NOT NULL DEFAULT 0 CHECK (size_bytes >= 0),
  kind         TEXT NOT NULL DEFAULT '',
  created_at   TEXT NOT NULL
)""",
        "CREATE INDEX IF NOT EXISTS idx_attachment_message ON attachment(message_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_attachment_unique ON attachment(message_id, sha256)",
    ),
    3: (
        """CREATE TABLE IF NOT EXISTS node_profile (
  node_key    TEXT PRIMARY KEY,
  name        TEXT NOT NULL DEFAULT '',
  etype       TEXT DEFAULT NULL
              CHECK (etype IS NULL OR etype IN ('person', 'organization', 'place',
                                                'event', 'concept', 'object')),
  description TEXT NOT NULL DEFAULT '',
  aliases     TEXT DEFAULT NULL,
  extras      TEXT NOT NULL DEFAULT '{}',
  updated_at  TEXT NOT NULL
)""",
        """CREATE TABLE IF NOT EXISTS graph_version (
  id         TEXT PRIMARY KEY,
  label      TEXT NOT NULL CHECK (length(trim(label)) > 0),
  note       TEXT NOT NULL DEFAULT '',
  node_count INTEGER NOT NULL DEFAULT 0 CHECK (node_count >= 0),
  edge_count INTEGER NOT NULL DEFAULT 0 CHECK (edge_count >= 0),
  payload    TEXT NOT NULL,
  created_at TEXT NOT NULL
)""",
        "CREATE INDEX IF NOT EXISTS idx_version_created ON graph_version(created_at DESC)",
    ),
}


# 连接参数集中在这里。仓储层每次查询都新开连接，任何一项变重都会乘以查询次数。
_TIMEOUT_S = 10.0
_BUSY_TIMEOUT_MS = 10_000


def connect(db_path: Path | str, *, writer: bool = False) -> sqlite3.Connection:
    """打开连接并设好 PRAGMA。调用方负责关闭。

    `synchronous` 只在写连接上设：它影响的是 COMMIT 时要不要 fsync，读连接根本
    用不上，而这条 PRAGMA 在部分磁盘上要花 2ms 级的时间——每查询一条连接，
    省下来就是整页重跑的体感。（它不能放进事务里改，所以只能开连接时设。）
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_TIMEOUT_S, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # foreign_keys 与 busy_timeout 是 per-connection 的，每条连接都得设。
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    if writer:
        # WAL + NORMAL 是本地单用户的常规配置：掉电最多丢最后几个已提交事务，不会坏库，
        # 换来的是每次 COMMIT 少一次 fsync——批量写图谱时这条是实打实的。
        conn.execute("PRAGMA synchronous = NORMAL")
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
    conn = connect(db_path, writer=True)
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
    conn = connect(db_path, writer=True)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= SCHEMA_VERSION:
            _ensure_tables(conn)
            return version
        conn.execute("PRAGMA journal_mode = WAL")  # 库级设置，建库时设一次就够
        if version == 0:
            conn.executescript(_schema_sql())
        else:
            _upgrade(conn, version)
        _ensure_tables(conn)
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _upgrade(conn: sqlite3.Connection, version: int) -> None:
    """把老库逐版本改到最新。

    每一步单独一个事务：中途失败就停在那一步、版本号不动，下次启动从那一步重来，
    不会出现"改了一半却记成已升级"。`executescript` 不能用（它会先隐式 COMMIT，
    把事务边界抹掉），所以迁移写成语句元组逐条执行。
    """
    for target in range(version + 1, SCHEMA_VERSION + 1):
        statements = _MIGRATIONS.get(target)
        if statements is None:  # pragma: no cover - 只会在漏写迁移脚本时发生
            raise RuntimeError(f"缺少从版本 {target - 1} 升级到 {target} 的迁移脚本")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {target}")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


def _schema_sql() -> str:
    """读建库脚本。

    打包成单文件 exe 时 `schema.sql` 不是 .py，静态分析看不见，得在 spec 的 datas 里
    显式带上。漏了的话健康检查照样返回 ok，只有浏览器连上、第一次访问数据库才炸——
    所以这里给一句能读懂的话，而不是让 FileNotFoundError 冒到界面最外层。
    """
    if not SCHEMA_PATH.is_file():
        raise RuntimeError(
            f"建库脚本不见了：{SCHEMA_PATH}。源码模式请检查 storage/ 是否完整；"
            "打包版请确认 CreatorFlow.spec 的 datas 里带了 storage/schema.sql。"
        )
    return SCHEMA_PATH.read_text(encoding="utf-8")


def _ensure_tables(conn: sqlite3.Connection) -> None:
    """确认 TABLE_NAMES 里的表真的都在。

    user_version 只说明"脚本跑完了"，不说明结构完整——半截建库、手动删表都会
    让版本号看着没问题。这种库如果被当成好的继续用，错误会晚很多才暴露，
    而且暴露在很难懂的地方（比如"找不到列"）。宁可开库时响一声。
    """
    missing = set(TABLE_NAMES) - set(table_names(conn))
    if missing:
        raise RuntimeError(
            "数据库结构不完整，缺少表：" + "、".join(sorted(missing)) + "。请删除后重建，或从备份恢复。"
        )


def table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows]
