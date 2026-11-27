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
    ExportFormat,
    LlmMode,
    MessageStatus,
    RelationType,
    ReviewStatus,
)
from core.ids import from_db_time, to_db_time
from core.schemas import (
    CandidateEntity,
    CandidateRelation,
    ExportRecord,
    Extraction,
    GraphEdge,
    GraphNode,
    Message,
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

    def delete_message(self, message_id: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM message WHERE id = ?", (message_id,))

    def set_message_status(self, message_id: str, status: MessageStatus) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("UPDATE message SET status = ? WHERE id = ?", (status.value, message_id))

    # ── 提取 ────────────────────────────────────────────────────────────
    def add_extraction(self, extraction: Extraction) -> Extraction:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "INSERT INTO extraction (id, message_id, model_name, llm_mode, prompt_version,"
                " entity_count, relation_count, status, error, summary, attempts, latency_ms,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    extraction.id,
                    extraction.message_id,
                    extraction.model_name,
                    extraction.llm_mode.value,
                    extraction.prompt_version,
                    extraction.entity_count,
                    extraction.relation_count,
                    extraction.status,
                    extraction.error,
                    extraction.summary,
                    extraction.attempts,
                    extraction.latency_ms,
                    to_db_time(extraction.created_at),
                ),
            )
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
            conn.executemany(
                "INSERT INTO candidate_entity (id, extraction_id, message_id, seq, name, etype,"
                " aliases, description, evidence, confidence, review_status, reviewer_note, edited,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        e.id,
                        e.extraction_id,
                        e.message_id,
                        e.seq,
                        e.name,
                        e.etype.value,
                        _dump(e.aliases),
                        e.description,
                        e.evidence,
                        e.confidence,
                        e.review_status.value,
                        e.reviewer_note,
                        1 if e.edited else 0,
                        to_db_time(e.created_at),
                        to_db_time(e.updated_at),
                    )
                    for e in entities
                ],
            )
            conn.executemany(
                "INSERT INTO candidate_relation (id, extraction_id, message_id, seq, from_id, to_id,"
                " rtype, description, evidence, confidence, review_status, reviewer_note,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.id,
                        r.extraction_id,
                        r.message_id,
                        r.seq,
                        r.from_id,
                        r.to_id,
                        r.rtype.value,
                        r.description,
                        r.evidence,
                        r.confidence,
                        r.review_status.value,
                        r.reviewer_note,
                        to_db_time(r.created_at),
                        to_db_time(r.updated_at),
                    )
                    for r in relations
                ],
            )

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
        """每条消息的审核进度：{message_id: {"total": n, "pending": n, "approved": n}}。"""
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT message_id, review_status, COUNT(*) AS n FROM candidate_entity"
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
            conn.execute(
                "INSERT INTO graph_node (id, key, name, etype, description, aliases, message_ids,"
                " mention_count, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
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
                ),
            )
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
            conn.execute(
                "INSERT INTO graph_edge (id, from_node, to_node, rtype, description, weight,"
                " support, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    edge.id,
                    edge.from_node,
                    edge.to_node,
                    edge.rtype.value,
                    edge.description,
                    edge.weight,
                    edge.support,
                    to_db_time(edge.created_at),
                ),
            )
        return edge

    def find_edge(self, from_node: str, to_node: str, rtype: RelationType) -> GraphEdge | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM graph_edge WHERE from_node = ? AND to_node = ? AND rtype = ?",
                (from_node, to_node, rtype.value),
            ).fetchone()
        return _edge(dict(row)) if row else None

    def bump_edge(self, edge: GraphEdge) -> GraphEdge:
        """同一条关系被第二份消息确认：支持数 +1，权重取较高者。"""
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE graph_edge SET support = support + 1, weight = MAX(weight, ?) WHERE id = ?",
                (edge.weight, edge.id),
            )
        return edge

    def delete_edge(self, edge_id: str) -> None:
        with database.write_tx(self.db_path) as conn:
            conn.execute("DELETE FROM graph_edge WHERE id = ?", (edge_id,))

    def graph_counts(self) -> tuple[int, int]:
        with database.read_conn(self.db_path) as conn:
            nodes = int(conn.execute("SELECT COUNT(*) FROM graph_node").fetchone()[0])
            edges = int(conn.execute("SELECT COUNT(*) FROM graph_edge").fetchone()[0])
        return nodes, edges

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
