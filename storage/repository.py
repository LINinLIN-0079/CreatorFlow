"""仓储层：所有 SQL 都在这里，服务层不写 SQL，UI 层不碰仓储之外的细节。

约定：
- 每个方法自己开关连接；写操作一律走 `write_tx()`，复合写入不拆开。
- 返回的是领域模型（`core.schemas`），不是 `sqlite3.Row`——上层不该关心列名。
- 不在这里做业务判断（能不能审核、要不要合并节点），那是 service 的事。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from core.enums import (
    Channel,
    EntityType,
    EventAction,
    ExportFormat,
    LlmMode,
    MessageStatus,
    RelationType,
    ReviewStatus,
    TargetType,
)
from core.ids import from_db_time, new_id, to_db_time, utcnow
from core.schemas import (
    Attachment,
    CandidateEntity,
    CandidateRelation,
    ExportRecord,
    Extraction,
    GraphEdge,
    GraphNode,
    GraphVersion,
    Message,
    NodeProfile,
    ReviewEvent,
)
from storage import database


def _json_list(raw: str) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _dump(value: Sequence[str]) -> str:
    return json.dumps(list(value), ensure_ascii=False)


# 插入语句集中在这里：单条写与批量写（replace_*）共用，改列名时只改一处。
_EXTRACTION_INSERT = (
    "INSERT INTO extraction (id, message_id, model_name, llm_mode, prompt_version,"
    " entity_count, relation_count, status, error, summary, attempts, latency_ms,"
    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_ENTITY_INSERT = (
    "INSERT INTO candidate_entity (id, extraction_id, message_id, seq, name, etype,"
    " aliases, description, evidence, confidence, review_status, reviewer_note, edited,"
    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_RELATION_INSERT = (
    "INSERT INTO candidate_relation (id, extraction_id, message_id, seq, from_id, to_id,"
    " rtype, description, evidence, confidence, review_status, reviewer_note,"
    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_ISSUE_INSERT = (
    "INSERT INTO validation_issue (id, message_id, code, detail, source_ref, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?)"
)
_NODE_INSERT = (
    "INSERT INTO graph_node (id, key, name, etype, description, aliases, message_ids,"
    " mention_count, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_EDGE_INSERT = (
    "INSERT INTO graph_edge (id, from_node, to_node, rtype, description, weight,"
    " support, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
# 增量写入用 upsert：变更集里勾中的条目才落库，没勾的保持原样。
_NODE_UPSERT = (
    "INSERT INTO graph_node (id, key, name, etype, description, aliases, message_ids,"
    " mention_count, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT(id) DO UPDATE SET name = excluded.name, etype = excluded.etype,"
    " description = excluded.description, aliases = excluded.aliases,"
    " message_ids = excluded.message_ids, mention_count = excluded.mention_count,"
    " updated_at = excluded.updated_at"
)
_EDGE_UPSERT = (
    "INSERT INTO graph_edge (id, from_node, to_node, rtype, description, weight,"
    " support, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT(id) DO UPDATE SET description = excluded.description,"
    " weight = excluded.weight, support = excluded.support"
)
_PROFILE_UPSERT = (
    "INSERT INTO node_profile (node_key, name, etype, description, aliases, extras,"
    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT(node_key) DO UPDATE SET name = excluded.name, etype = excluded.etype,"
    " description = excluded.description, aliases = excluded.aliases,"
    " extras = excluded.extras, updated_at = excluded.updated_at"
)


def _extraction_row(item: Extraction) -> tuple[Any, ...]:
    return (
        item.id,
        item.message_id,
        item.model_name,
        item.llm_mode.value,
        item.prompt_version,
        item.entity_count,
        item.relation_count,
        item.status,
        item.error,
        item.summary,
        item.attempts,
        item.latency_ms,
        to_db_time(item.created_at),
    )


def _entity_row(entity: CandidateEntity) -> tuple[Any, ...]:
    return (
        entity.id,
        entity.extraction_id,
        entity.message_id,
        entity.seq,
        entity.name,
        entity.etype.value,
        _dump(entity.aliases),
        entity.description,
        entity.evidence,
        entity.confidence,
        entity.review_status.value,
        entity.reviewer_note,
        1 if entity.edited else 0,
        to_db_time(entity.created_at),
        to_db_time(entity.updated_at),
    )


def _relation_row(relation: CandidateRelation) -> tuple[Any, ...]:
    return (
        relation.id,
        relation.extraction_id,
        relation.message_id,
        relation.seq,
        relation.from_id,
        relation.to_id,
        relation.rtype.value,
        relation.description,
        relation.evidence,
        relation.confidence,
        relation.review_status.value,
        relation.reviewer_note,
        to_db_time(relation.created_at),
        to_db_time(relation.updated_at),
    )


def _node_row(node: GraphNode) -> tuple[Any, ...]:
    return (
        node.id,
        node.key,
        node.name,
        node.etype.value,
        node.description,
        _dump(node.aliases),
        _dump(node.message_ids),
        node.mention_count,
        to_db_time(node.created_at),
        to_db_time(node.updated_at),
    )


def _edge_row(edge: GraphEdge) -> tuple[Any, ...]:
    return (
        edge.id,
        edge.from_node,
        edge.to_node,
        edge.rtype.value,
        edge.description,
        edge.weight,
        edge.support,
        to_db_time(edge.created_at),
    )


def _message(row: dict[str, Any]) -> Message:
    return Message(
        id=row["id"],
        title=row["title"],
        channel=Channel(row["channel"]),
        sender=row["sender"],
        sent_at=from_db_time(row["sent_at"]) if row["sent_at"] else None,
        raw_text=row["raw_text"],
        note=row["note"],
        status=MessageStatus(row["status"]),
        created_at=from_db_time(row["created_at"]),
    )


def _extraction(row: dict[str, Any]) -> Extraction:
    return Extraction(
        id=row["id"],
        message_id=row["message_id"],
        model_name=row["model_name"],
        llm_mode=LlmMode(row["llm_mode"]),
        prompt_version=row["prompt_version"],
        entity_count=row["entity_count"],
        relation_count=row["relation_count"],
        status=row["status"],
        error=row["error"],
        summary=row["summary"],
        attempts=row["attempts"],
        latency_ms=row["latency_ms"],
        created_at=from_db_time(row["created_at"]),
    )


def _entity(row: dict[str, Any]) -> CandidateEntity:
    return CandidateEntity(
        id=row["id"],
        extraction_id=row["extraction_id"],
        message_id=row["message_id"],
        seq=row["seq"],
        name=row["name"],
        etype=EntityType(row["etype"]),
        aliases=_json_list(row["aliases"]),
        description=row["description"],
        evidence=row["evidence"],
        confidence=row["confidence"],
        review_status=ReviewStatus(row["review_status"]),
        reviewer_note=row["reviewer_note"],
        edited=bool(row["edited"]),
        created_at=from_db_time(row["created_at"]),
        updated_at=from_db_time(row["updated_at"]),
    )


def _relation(row: dict[str, Any]) -> CandidateRelation:
    return CandidateRelation(
        id=row["id"],
        extraction_id=row["extraction_id"],
        message_id=row["message_id"],
        seq=row["seq"],
        from_id=row["from_id"],
        to_id=row["to_id"],
        rtype=RelationType(row["rtype"]),
        description=row["description"],
        evidence=row["evidence"],
        confidence=row["confidence"],
        review_status=ReviewStatus(row["review_status"]),
        reviewer_note=row["reviewer_note"],
        created_at=from_db_time(row["created_at"]),
        updated_at=from_db_time(row["updated_at"]),
    )


def _node(row: dict[str, Any]) -> GraphNode:
    return GraphNode(
        id=row["id"],
        key=row["key"],
        name=row["name"],
        etype=EntityType(row["etype"]),
        description=row["description"],
        aliases=_json_list(row["aliases"]),
        message_ids=_json_list(row["message_ids"]),
        mention_count=row["mention_count"],
        created_at=from_db_time(row["created_at"]),
        updated_at=from_db_time(row["updated_at"]),
    )


def _edge(row: dict[str, Any]) -> GraphEdge:
    return GraphEdge(
        id=row["id"],
        from_node=row["from_node"],
        to_node=row["to_node"],
        rtype=RelationType(row["rtype"]),
        description=row["description"],
        weight=row["weight"],
        support=row["support"],
        created_at=from_db_time(row["created_at"]),
    )


def _event(row: dict[str, Any]) -> ReviewEvent:
    return ReviewEvent(
        id=row["id"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        action=row["action"],
        before_status=row["before_status"],
        after_status=row["after_status"],
        before_text=row["before_text"],
        after_text=row["after_text"],
        actor_type=row["actor_type"],
        actor_label=row["actor_label"],
        note=row["note"],
        created_at=from_db_time(row["created_at"]),
    )


def _export(row: dict[str, Any]) -> ExportRecord:
    return ExportRecord(
        id=row["id"],
        export_format=ExportFormat(row["export_format"]),
        file_path=row["file_path"],
        file_sha256=row["file_sha256"],
        node_count=row["node_count"],
        edge_count=row["edge_count"],
        message_count=row["message_count"],
        created_at=from_db_time(row["created_at"]),
    )


def _attachment(row: dict[str, Any]) -> Attachment:
    return Attachment(
        id=row["id"],
        message_id=row["message_id"],
        filename=row["filename"],
        stored_name=row["stored_name"],
        sha256=row["sha256"],
        size_bytes=row["size_bytes"],
        kind=row["kind"],
        created_at=from_db_time(row["created_at"]),
    )


def _dump_obj(value: dict[str, str]) -> str:
    return json.dumps({str(k): str(v) for k, v in value.items()}, ensure_ascii=False)


def _json_obj(raw: str) -> dict[str, str]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(value, dict):
        return {}
    return {str(k): str(v) for k, v in value.items()}


def _profile(row: dict[str, Any]) -> NodeProfile:
    aliases: list[str] | None = None
    if row["aliases"] is not None:
        try:
            parsed = json.loads(row["aliases"] or "[]")
        except json.JSONDecodeError:
            parsed = []
        aliases = [str(item) for item in parsed] if isinstance(parsed, list) else []
    return NodeProfile(
        node_key=row["node_key"],
        name=row["name"],
        etype=EntityType(row["etype"]) if row["etype"] else None,
        description=row["description"],
        aliases=aliases,
        extras=_json_obj(row["extras"]),
        updated_at=from_db_time(row["updated_at"]),
    )


def _version(row: dict[str, Any]) -> GraphVersion:
    return GraphVersion(
        id=row["id"],
        label=row["label"],
        note=row["note"],
        node_count=row["node_count"],
        edge_count=row["edge_count"],
        created_at=from_db_time(row["created_at"]),
    )


class Repository:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    def init(self) -> None:
        database.init_db(self.db_path)

    # ── 消息 ────────────────────────────────────────────────────────────
    def add_message(self, message: Message) -> Message:
        return self.add_messages([message])[0]

    def add_messages(self, messages: Sequence[Message]) -> list[Message]:
        with database.write_tx(self.db_path) as conn:
            conn.executemany(
                "INSERT INTO message (id, title, channel, sender, sent_at, raw_text, note, status,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        m.id,
                        m.title,
                        m.channel.value,
                        m.sender,
                        to_db_time(m.sent_at) if m.sent_at else None,
                        m.raw_text,
                        m.note,
                        m.status.value,
                        to_db_time(m.created_at),
                    )
                    for m in messages
                ],
            )
        return list(messages)

    def get_message(self, message_id: str) -> Message | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM message WHERE id = ?", (message_id,)).fetchone()
        return _message(dict(row)) if row else None

    def list_messages(self, *, limit: int | None = None) -> list[Message]:
        # 时间只精确到秒，同一秒导入的几条要靠 rowid 分出先后；
        # EXPLAIN 里那句 "USE TEMP B-TREE FOR LAST TERM" 只是给同秒的记录内排序，
        # 不是全表排序——所以这里保留 rowid，不为了消掉一次小排序去改语义。
        sql = "SELECT * FROM message ORDER BY created_at DESC, rowid DESC"
        params: tuple[Any, ...] = ()
        if limit:
            sql += " LIMIT ?"
            params = (limit,)
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_message(dict(row)) for row in rows]

    def count_messages(self) -> int:
        with database.read_conn(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM message").fetchone()[0])

    def delete_message(self, message_id: str) -> int:
        """删消息，连同它在图谱上的痕迹，并记一条事件。返回删掉的图谱节点数。

        candidate_* / extraction / validation_issue 靠外键级联；图谱是另一组表，
        节点里挂着 message_ids 数组，必须手动把这条消息摘掉，摘空的节点连边一起删。
        以前只删 message 一行，图上就留下"来源已被删除"的孤儿节点。
        """
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM message WHERE id = ?", (message_id,))
            rows = conn.execute("SELECT id, message_ids FROM graph_node").fetchall()
            removed = 0
            for row in rows:
                before = _json_list(row["message_ids"])
                kept = [mid for mid in before if mid != message_id]
                if len(kept) == len(before):
                    continue
                if kept:
                    conn.execute(
                        "UPDATE graph_node SET message_ids = ?, updated_at = ? WHERE id = ?",
                        (_dump(kept), to_db_time(utcnow()), row["id"]),
                    )
                else:
                    conn.execute(
                        "DELETE FROM graph_edge WHERE from_node = ? OR to_node = ?",
                        (row["id"], row["id"]),
                    )
                    conn.execute("DELETE FROM graph_node WHERE id = ?", (row["id"],))
                    removed += 1
            conn.execute(
                "INSERT INTO review_event (id, target_type, target_id, action, before_status,"
                " after_status, before_text, after_text, actor_type, actor_label, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id("review"),
                    TargetType.message.value,
                    message_id,
                    EventAction.reset.value,
                    None,
                    None,
                    None,
                    None,
                    "human",
                    "local_user",
                    f"删除消息，同时清掉图谱里的 {removed} 个节点",
                    to_db_time(utcnow()),
                ),
            )
        return removed

    def set_message_status(self, message_id: str, status: MessageStatus) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("UPDATE message SET status = ? WHERE id = ?", (status.value, message_id))

    # ── 导入原件 ────────────────────────────────────────────────────────
    def add_attachment(self, attachment: Attachment) -> Attachment:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO attachment (id, message_id, filename, stored_name, sha256,"
                " size_bytes, kind, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    attachment.id,
                    attachment.message_id,
                    attachment.filename,
                    attachment.stored_name,
                    attachment.sha256,
                    attachment.size_bytes,
                    attachment.kind,
                    to_db_time(attachment.created_at),
                ),
            )
        return attachment

    def find_attachment(self, message_id: str, sha256: str) -> Attachment | None:
        """按内容找同一条消息下的附件：同一份文件重复导入不该多存一份。"""
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM attachment WHERE message_id = ? AND sha256 = ?",
                (message_id, sha256),
            ).fetchone()
        return _attachment(dict(row)) if row else None

    def list_attachments(self, message_id: str) -> list[Attachment]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM attachment WHERE message_id = ? ORDER BY created_at",
                (message_id,),
            ).fetchall()
        return [_attachment(dict(row)) for row in rows]

    def count_attachments(self) -> int:
        with database.read_conn(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM attachment").fetchone()[0])

    # ── 提取 ────────────────────────────────────────────────────────────
    def add_extraction(self, extraction: Extraction) -> Extraction:
        with database.write_tx(self.db_path) as conn:
            conn.execute(_EXTRACTION_INSERT, _extraction_row(extraction))
        return extraction

    def latest_extraction(self, message_id: str) -> Extraction | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM extraction WHERE message_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (message_id,),
            ).fetchone()
        return _extraction(dict(row)) if row else None

    def count_extractions(self) -> int:
        with database.read_conn(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM extraction").fetchone()[0])

    def clear_candidates(self, message_id: str) -> int:
        """重新提取前清掉旧的候选与问题：留着两批会让人分不清哪条是最新的。"""
        with database.write_tx(self.db_path) as conn:
            old = int(
                conn.execute(
                    "SELECT COUNT(*) FROM candidate_entity WHERE message_id = ?", (message_id,)
                ).fetchone()[0]
            )
            conn.execute("DELETE FROM candidate_entity WHERE message_id = ?", (message_id,))
            conn.execute("DELETE FROM validation_issue WHERE message_id = ?", (message_id,))
        return old

    # ── 候选实体 / 关系 ─────────────────────────────────────────────────
    def add_candidates(
        self,
        entities: Sequence[CandidateEntity],
        relations: Sequence[CandidateRelation],
    ) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.executemany(_ENTITY_INSERT, [_entity_row(item) for item in entities])
            conn.executemany(_RELATION_INSERT, [_relation_row(item) for item in relations])

    def replace_extraction(
        self,
        extraction: Extraction,
        entities: Sequence[CandidateEntity],
        relations: Sequence[CandidateRelation],
        issues: Sequence[dict[str, Any]],
        status: MessageStatus | None = None,
    ) -> int:
        """一次提取的完整落库：旧候选、新留痕、新候选、问题清单，同一个事务。

        以前是六个独立事务（清旧 → 记留痕 → 写实体 → 写关系 → 写问题 → 改状态），
        中途异常就留下"旧候选删了、新候选没写"的空消息——恰好是最难查的那种状态。
        这里把删除数一并返回，给调用方写日志用。
        """
        with database.write_tx(self.db_path) as conn:
            old = int(
                conn.execute(
                    "SELECT COUNT(*) FROM candidate_entity WHERE message_id = ?",
                    (extraction.message_id,),
                ).fetchone()[0]
            )
            conn.execute("DELETE FROM candidate_entity WHERE message_id = ?", (extraction.message_id,))
            conn.execute("DELETE FROM validation_issue WHERE message_id = ?", (extraction.message_id,))
            conn.execute(_EXTRACTION_INSERT, _extraction_row(extraction))
            conn.executemany(_ENTITY_INSERT, [_entity_row(item) for item in entities])
            conn.executemany(_RELATION_INSERT, [_relation_row(item) for item in relations])
            if issues:
                conn.executemany(
                    _ISSUE_INSERT,
                    [
                        (
                            row["id"],
                            row["message_id"],
                            row["code"],
                            row["detail"],
                            row["source_ref"],
                            to_db_time(row["created_at"]),
                        )
                        for row in issues
                    ],
                )
            if status is not None:
                conn.execute(
                    "UPDATE message SET status = ? WHERE id = ?",
                    (status.value, extraction.message_id),
                )
        return old

    def list_entities(self, message_id: str | None = None) -> list[CandidateEntity]:
        sql = "SELECT * FROM candidate_entity"
        params: tuple[Any, ...] = ()
        if message_id:
            sql += " WHERE message_id = ?"
            params = (message_id,)
        sql += " ORDER BY message_id, seq"
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_entity(dict(row)) for row in rows]

    def list_relations(self, message_id: str | None = None) -> list[CandidateRelation]:
        sql = "SELECT * FROM candidate_relation"
        params: tuple[Any, ...] = ()
        if message_id:
            sql += " WHERE message_id = ?"
            params = (message_id,)
        sql += " ORDER BY message_id, seq"
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_relation(dict(row)) for row in rows]

    def get_entity(self, entity_id: str) -> CandidateEntity | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM candidate_entity WHERE id = ?", (entity_id,)).fetchone()
        return _entity(dict(row)) if row else None

    def get_relation(self, relation_id: str) -> CandidateRelation | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM candidate_relation WHERE id = ?", (relation_id,)
            ).fetchone()
        return _relation(dict(row)) if row else None

    def save_entity(self, entity: CandidateEntity) -> CandidateEntity:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE candidate_entity SET name = ?, etype = ?, aliases = ?, description = ?,"
                " confidence = ?, review_status = ?, reviewer_note = ?, edited = ?, updated_at = ?"
                " WHERE id = ?",
                (
                    entity.name,
                    entity.etype.value,
                    _dump(entity.aliases),
                    entity.description,
                    entity.confidence,
                    entity.review_status.value,
                    entity.reviewer_note,
                    1 if entity.edited else 0,
                    to_db_time(entity.updated_at),
                    entity.id,
                ),
            )
        return entity

    def save_relation(self, relation: CandidateRelation) -> CandidateRelation:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE candidate_relation SET rtype = ?, description = ?, review_status = ?,"
                " reviewer_note = ?, updated_at = ? WHERE id = ?",
                (
                    relation.rtype.value,
                    relation.description,
                    relation.review_status.value,
                    relation.reviewer_note,
                    to_db_time(relation.updated_at),
                    relation.id,
                ),
            )
        return relation

    def approved_entities(self) -> list[CandidateEntity]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM candidate_entity WHERE review_status = 'approved' ORDER BY message_id, seq"
            ).fetchall()
        return [_entity(dict(row)) for row in rows]

    def approved_relations(self) -> list[CandidateRelation]:
        """只取两端都已采纳的关系。

        人可能只采纳了关系、把某一端驳回了——这种关系不能进图谱，
        否则图上会凭空出现一个"没有实体的端点"。
        """
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT r.* FROM candidate_relation r"
                " JOIN candidate_entity a ON a.id = r.from_id"
                " JOIN candidate_entity b ON b.id = r.to_id"
                " WHERE r.review_status = 'approved'"
                "   AND a.review_status = 'approved' AND b.review_status = 'approved'"
                " ORDER BY r.message_id, r.seq"
            ).fetchall()
        return [_relation(dict(row)) for row in rows]

    def review_counts(self) -> dict[str, int]:
        """待审 / 已采纳 / 已驳回，实体与关系分开数。"""
        with database.read_conn(self.db_path) as conn:
            entity_rows = conn.execute(
                "SELECT review_status, COUNT(*) AS n FROM candidate_entity GROUP BY review_status"
            ).fetchall()
            relation_rows = conn.execute(
                "SELECT review_status, COUNT(*) AS n FROM candidate_relation GROUP BY review_status"
            ).fetchall()
        counts = {f"entity_{key}": 0 for key in ("needs_review", "approved", "rejected")}
        counts.update({f"relation_{key}": 0 for key in ("needs_review", "approved", "rejected")})
        for prefix, rows in (("entity", entity_rows), ("relation", relation_rows)):
            for row in rows:
                counts[f"{prefix}_{row['review_status']}"] = int(row["n"])
        return counts

    def message_review_progress(self) -> dict[str, dict[str, int]]:
        """每条消息的审核进度：{message_id: {"total": n, "pending": n, "approved": n}}。

        实体与关系都算——导入页显示"还剩 2 条待审"时，那两条可能就是关系。
        以前只数实体，于是"实体都审完了、关系还没审"的消息会显示成 0 待审。
        """
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT message_id, review_status, COUNT(*) AS n FROM candidate_entity"
                " GROUP BY message_id, review_status"
                " UNION ALL"
                " SELECT message_id, review_status, COUNT(*) AS n FROM candidate_relation"
                " GROUP BY message_id, review_status"
            ).fetchall()
        progress: dict[str, dict[str, int]] = {}
        for row in rows:
            slot = progress.setdefault(
                row["message_id"], {"total": 0, "pending": 0, "approved": 0, "rejected": 0}
            )
            slot["total"] += int(row["n"])
            key = "pending" if row["review_status"] == "needs_review" else row["review_status"]
            slot[key] = slot.get(key, 0) + int(row["n"])
        return progress

    # ── 校验问题 ────────────────────────────────────────────────────────
    def add_issues(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        with database.write_tx(self.db_path) as conn:
            conn.executemany(
                "INSERT INTO validation_issue (id, message_id, code, detail, source_ref, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        row["id"],
                        row["message_id"],
                        row["code"],
                        row["detail"],
                        row["source_ref"],
                        to_db_time(row["created_at"]),
                    )
                    for row in rows
                ],
            )

    def list_issues(self, message_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM validation_issue"
        params: tuple[Any, ...] = ()
        if message_id:
            sql += " WHERE message_id = ?"
            params = (message_id,)
        sql += " ORDER BY created_at DESC"
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ── 图谱 ────────────────────────────────────────────────────────────
    def list_nodes(self) -> list[GraphNode]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM graph_node ORDER BY mention_count DESC, name"
            ).fetchall()
        return [_node(dict(row)) for row in rows]

    def get_node(self, node_id: str) -> GraphNode | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM graph_node WHERE id = ?", (node_id,)).fetchone()
        return _node(dict(row)) if row else None

    def find_node(self, key: str) -> GraphNode | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM graph_node WHERE key = ?", (key,)).fetchone()
        return _node(dict(row)) if row else None

    def add_node(self, node: GraphNode) -> GraphNode:
        with database.write_tx(self.db_path) as conn:
            conn.execute(_NODE_INSERT, _node_row(node))
        return node

    def update_node(self, node: GraphNode) -> GraphNode:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE graph_node SET name = ?, etype = ?, description = ?, aliases = ?,"
                " message_ids = ?, mention_count = ?, updated_at = ? WHERE id = ?",
                (
                    node.name,
                    node.etype.value,
                    node.description,
                    _dump(node.aliases),
                    _dump(node.message_ids),
                    node.mention_count,
                    to_db_time(node.updated_at),
                    node.id,
                ),
            )
        return node

    def delete_node(self, node_id: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_node WHERE id = ?", (node_id,))

    def clear_graph(self) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_edge")
            conn.execute("DELETE FROM graph_node")

    def list_edges(self) -> list[GraphEdge]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM graph_edge ORDER BY support DESC, id").fetchall()
        return [_edge(dict(row)) for row in rows]

    def add_edge(self, edge: GraphEdge) -> GraphEdge:
        with database.write_tx(self.db_path) as conn:
            conn.execute(_EDGE_INSERT, _edge_row(edge))
        return edge

    def replace_graph(
        self, nodes: Sequence[GraphNode], edges: Sequence[GraphEdge]
    ) -> None:
        """整图替换：清空 + 写入在同一个事务里。

        以前是"清空一个事务，然后每节点、每边各开一个事务"：480 节点 360 边
        就是 840 次 COMMIT（实测 rebuild 1948ms），而且中途失败会留下一张半成品图。
        """
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_edge")
            conn.execute("DELETE FROM graph_node")
            conn.executemany(_NODE_INSERT, [_node_row(item) for item in nodes])
            conn.executemany(_EDGE_INSERT, [_edge_row(item) for item in edges])

    def find_edge(self, from_node: str, to_node: str, rtype: RelationType) -> GraphEdge | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM graph_edge WHERE from_node = ? AND to_node = ? AND rtype = ?",
                (from_node, to_node, rtype.value),
            ).fetchone()
        return _edge(dict(row)) if row else None

    def delete_edge(self, edge_id: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_edge WHERE id = ?", (edge_id,))

    def graph_counts(self) -> tuple[int, int]:
        with database.read_conn(self.db_path) as conn:
            nodes = int(conn.execute("SELECT COUNT(*) FROM graph_node").fetchone()[0])
            edges = int(conn.execute("SELECT COUNT(*) FROM graph_edge").fetchone()[0])
        return nodes, edges

    # ── 增量写入：变更集里只应用勾选的那几条 ──────────────────────────────
    def upsert_graph(self, nodes: Sequence[GraphNode], edges: Sequence[GraphEdge]) -> None:
        """"只把这几个写进去"：不删任何东西，一个事务。

        「生成图谱」按用户勾选的实体生成，图上原有的点与边必须原样留着，
        所以这里不能用 replace_graph 的那套"先清空"。
        """
        with database.write_tx(self.db_path) as conn:
            conn.executemany(_NODE_UPSERT, [_node_row(item) for item in nodes])
            conn.executemany(_EDGE_UPSERT, [_edge_row(item) for item in edges])

    def upsert_node(self, node: GraphNode) -> GraphNode:
        with database.write_tx(self.db_path) as conn:
            conn.execute(_NODE_UPSERT, _node_row(node))
        return node

    def upsert_edge(self, edge: GraphEdge) -> GraphEdge:
        with database.write_tx(self.db_path) as conn:
            conn.execute(_EDGE_UPSERT, _edge_row(edge))
        return edge

    # ── 节点档案：用户手改的覆盖项 ───────────────────────────────────────
    def save_profile(self, profile: NodeProfile) -> NodeProfile:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                _PROFILE_UPSERT,
                (
                    profile.node_key,
                    profile.name,
                    profile.etype.value if profile.etype else None,
                    profile.description,
                    None if profile.aliases is None else _dump(profile.aliases),
                    _dump_obj(profile.extras),
                    to_db_time(profile.updated_at),
                ),
            )
        return profile

    def get_profile(self, node_key: str) -> NodeProfile | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM node_profile WHERE node_key = ?", (node_key,)
            ).fetchone()
        return _profile(dict(row)) if row else None

    def list_profiles(self) -> list[NodeProfile]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM node_profile ORDER BY updated_at DESC").fetchall()
        return [_profile(dict(row)) for row in rows]

    def delete_profile(self, node_key: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM node_profile WHERE node_key = ?", (node_key,))

    # ── 版本快照 ────────────────────────────────────────────────────────
    def add_version(
        self,
        label: str,
        note: str,
        nodes: Sequence[GraphNode],
        edges: Sequence[GraphEdge],
    ) -> GraphVersion:
        created = utcnow()
        payload = json.dumps(
            {
                "nodes": [item.model_dump(mode="json") for item in nodes],
                "edges": [item.model_dump(mode="json") for item in edges],
            },
            ensure_ascii=False,
        )
        version = GraphVersion(
            id=new_id("version"),
            label=label.strip()[:40] or "未命名",
            note=note.strip()[:200],
            node_count=len(nodes),
            edge_count=len(edges),
            created_at=created,
        )
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO graph_version (id, label, note, node_count, edge_count, payload,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    version.id,
                    version.label,
                    version.note,
                    version.node_count,
                    version.edge_count,
                    payload,
                    to_db_time(created),
                ),
            )
        return version

    def list_versions(self, limit: int = 30) -> list[GraphVersion]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, label, note, node_count, edge_count, created_at FROM graph_version"
                " ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_version(dict(row)) for row in rows]

    def load_version(
        self, version_id: str
    ) -> tuple[GraphVersion, list[GraphNode], list[GraphEdge]] | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM graph_version WHERE id = ?", (version_id,)
            ).fetchone()
        if not row:
            return None
        record = dict(row)
        try:
            payload = json.loads(record["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        nodes = [GraphNode.model_validate(item) for item in payload.get("nodes", [])]
        edges = [GraphEdge.model_validate(item) for item in payload.get("edges", [])]
        return _version(record), nodes, edges

    def delete_version(self, version_id: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_version WHERE id = ?", (version_id,))

    # ── 事件与导出 ──────────────────────────────────────────────────────
    def add_event(self, event: ReviewEvent) -> ReviewEvent:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO review_event (id, target_type, target_id, action, before_status,"
                " after_status, before_text, after_text, actor_type, actor_label, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.id,
                    event.target_type.value,
                    event.target_id,
                    event.action.value,
                    event.before_status,
                    event.after_status,
                    event.before_text,
                    event.after_text,
                    event.actor_type.value,
                    event.actor_label,
                    event.note,
                    to_db_time(event.created_at),
                ),
            )
        return event

    def clear_events(self) -> None:
        """清空事件流。消息删掉之后，事件里的 target_id 已经指不到东西了。"""
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM review_event")

    def list_events(self, limit: int = 20) -> list[ReviewEvent]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM review_event ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_event(dict(row)) for row in rows]

    def add_export(self, record: ExportRecord) -> ExportRecord:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO export_record (id, export_format, file_path, file_sha256, node_count,"
                " edge_count, message_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.export_format.value,
                    record.file_path,
                    record.file_sha256,
                    record.node_count,
                    record.edge_count,
                    record.message_count,
                    to_db_time(record.created_at),
                ),
            )
        return record

    def list_exports(self, limit: int = 20) -> list[ExportRecord]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM export_record ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_export(dict(row)) for row in rows]

    def count_exports(self) -> int:
        with database.read_conn(self.db_path) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM export_record").fetchone()[0])
