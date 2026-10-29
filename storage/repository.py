"""数据访问层：所有 SQL 都只出现在这里。

约定：
- 每个方法自己开关连接，不把 `Connection` 泄漏给上层（Streamlit 会反复重跑脚本，
  长连接很容易踩线程问题）。
- 写复合数据（一版内容 + 主张 + 关联 + 问题）用 `add_content_bundle()`，单事务。
- `review_status` 的写入口是 `set_claim_status()`，正常情况下只由
  `services/review_service.mark_claim()` 调用。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from core.enums import ContentType, ReviewStatus
from core.ids import from_db_time, to_db_time, utcnow
from core.schemas import (
    AudienceInsight,
    ChannelPlanItem,
    Claim,
    ClaimSource,
    ContentDraft,
    ContentPillar,
    ExecutionStep,
    ExportRecord,
    KeyMessage,
    Project,
    PromptRun,
    ReviewEvent,
    SourceDocument,
    StrategyDraft,
    ValidationIssue,
)
from storage import database

_LINKS_SQL = (
    "SELECT claim_id, source_id, link_status FROM claim_source WHERE claim_id IN ({})"
)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return default
    return parsed if isinstance(parsed, type(default)) else default


class Repository:
    """一个项目库的全部读写。`db_path` 由 `Settings.db_path` 决定。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)

    # ── 建库 ────────────────────────────────────────────────────────────
    def init(self) -> int:
        return database.init_db(self.db_path)

    # ── 项目 ────────────────────────────────────────────────────────────
    def create_project(self, project: Project) -> Project:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO project (id, name, project_type, background, goals, audiences,
                       platforms, tone, content_constraints, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    project.id,
                    project.name,
                    str(project.project_type),
                    project.background,
                    project.goals,
                    project.audiences,
                    project.platforms,
                    project.tone,
                    project.content_constraints,
                    to_db_time(project.created_at),
                    to_db_time(project.updated_at),
                ),
            )
        return project

    def update_project(self, project: Project) -> Project:
        """更新可变字段；`updated_at` 由调用方给新值（"改"=新时间戳）。"""
        with database.write_tx(self.db_path) as conn:
            cursor = conn.execute(
                """UPDATE project SET name=?, project_type=?, background=?, goals=?,
                       audiences=?, platforms=?, tone=?, content_constraints=?, updated_at=?
                   WHERE id=?""",
                (
                    project.name,
                    str(project.project_type),
                    project.background,
                    project.goals,
                    project.audiences,
                    project.platforms,
                    project.tone,
                    project.content_constraints,
                    to_db_time(project.updated_at),
                    project.id,
                ),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"项目不存在：{project.id}")
        return project

    def get_project(self, project_id: str) -> Project | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM project WHERE id=?", (project_id,)).fetchone()
        return _project_from_row(row) if row else None

    def list_projects(self) -> list[Project]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM project ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
        return [_project_from_row(row) for row in rows]

    # ── 资料 ────────────────────────────────────────────────────────────
    def add_source(self, source: SourceDocument) -> SourceDocument:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO source_document
                       (project_id, source_id, title, content, source_type, is_demo_data, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    source.project_id,
                    source.source_id,
                    source.title,
                    source.content,
                    str(source.source_type),
                    int(source.is_demo_data),
                    to_db_time(source.created_at),
                ),
            )
        return source

    def get_source(self, project_id: str, source_id: str) -> SourceDocument | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM source_document WHERE project_id=? AND source_id=?",
                (project_id, source_id),
            ).fetchone()
        return _source_from_row(row) if row else None

    def list_sources(self, project_id: str) -> list[SourceDocument]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM source_document WHERE project_id=? ORDER BY created_at, source_id",
                (project_id,),
            ).fetchall()
        return [_source_from_row(row) for row in rows]

    def source_ids(self, project_id: str) -> set[str]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT source_id FROM source_document WHERE project_id=?", (project_id,)
            ).fetchall()
        return {row["source_id"] for row in rows}

    def update_source(
        self,
        project_id: str,
        source_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
    ) -> SourceDocument | None:
        """改标题/正文。

        为什么改内容要丢掉旧的关联：`claim_source` 记的是"这句主张引用过这条资料"，
        资料正文一改，原来的关联就可能不再成立（改之前能支持，改之后支持不了）。
        所以这里把这条资料的关联降级——把 `link_status='validated'` 的关联删掉，
        让相关主张在下一次校验时重新走一遍来源校验，而不是继续挂着旧的"已验证"。
        """
        current = self.get_source(project_id, source_id)
        if current is None:
            return None
        new_title = current.title if title is None else title
        new_content = current.content if content is None else content
        content_changed = new_content != current.content
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE source_document SET title=?, content=? WHERE project_id=? AND source_id=?",
                (new_title, new_content, project_id, source_id),
            )
            if content_changed:
                conn.execute(
                    """DELETE FROM claim_source
                       WHERE project_id=? AND source_id=? AND link_status='validated'""",
                    (project_id, source_id),
                )
        return self.get_source(project_id, source_id)

    def delete_source(self, project_id: str, source_id: str) -> bool:
        """删除资料会级联删掉引用它的 claim_source 关联（外键 ON DELETE CASCADE）。"""
        with database.write_tx(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM source_document WHERE project_id=? AND source_id=?",
                (project_id, source_id),
            )
            return cursor.rowcount > 0

    # ── 模型调用留痕 ────────────────────────────────────────────────────
    def add_prompt_run(self, run: PromptRun) -> PromptRun:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO prompt_run (id, project_id, stage, prompt_module, prompt_version,
                       prompt_sha256, model_name, llm_mode, request_hash, idempotency_key,
                       attempt, status, error_class, latency_ms, input_tokens, output_tokens,
                       response_text, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run.id,
                    run.project_id,
                    str(run.stage),
                    run.prompt_module,
                    run.prompt_version,
                    run.prompt_sha256,
                    run.model_name,
                    str(run.llm_mode),
                    run.request_hash,
                    run.idempotency_key,
                    run.attempt,
                    run.status,
                    run.error_class,
                    run.latency_ms,
                    run.input_tokens,
                    run.output_tokens,
                    run.response_text,
                    to_db_time(run.created_at),
                ),
            )
        return run

    def get_prompt_run(self, run_id: str) -> PromptRun | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM prompt_run WHERE id=?", (run_id,)).fetchone()
        return _prompt_run_from_row(row) if row else None

    # ── 策略 ────────────────────────────────────────────────────────────
    def next_strategy_version(self, project_id: str) -> int:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM strategy_draft WHERE project_id=?",
                (project_id,),
            ).fetchone()
        return int(row["v"])

    def add_strategy(self, draft: StrategyDraft) -> StrategyDraft:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO strategy_draft (id, project_id, version, objective,
                       audience_insights, key_messages, content_pillars, channel_plan,
                       execution_checklist, missing_information, prompt_run_id, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    draft.id,
                    draft.project_id,
                    draft.version,
                    draft.objective,
                    _dumps([item.model_dump(mode="json") for item in draft.audience_insights]),
                    _dumps([item.model_dump(mode="json") for item in draft.key_messages]),
                    _dumps([item.model_dump(mode="json") for item in draft.content_pillars]),
                    _dumps([item.model_dump(mode="json") for item in draft.channel_plan]),
                    _dumps([item.model_dump(mode="json") for item in draft.execution_checklist]),
                    _dumps(list(draft.missing_information)),
                    draft.prompt_run_id,
                    to_db_time(draft.created_at),
                ),
            )
        return draft

    def get_strategy(self, strategy_id: str) -> StrategyDraft | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM strategy_draft WHERE id=?", (strategy_id,)
            ).fetchone()
        return _strategy_from_row(row) if row else None

    def latest_strategy(self, project_id: str) -> StrategyDraft | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM strategy_draft WHERE project_id=? ORDER BY version DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return _strategy_from_row(row) if row else None

    def list_strategies(self, project_id: str) -> list[StrategyDraft]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM strategy_draft WHERE project_id=? ORDER BY version DESC",
                (project_id,),
            ).fetchall()
        return [_strategy_from_row(row) for row in rows]

    # ── 内容 ────────────────────────────────────────────────────────────
    def next_content_version(self, project_id: str, content_type: ContentType) -> int:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                """SELECT COALESCE(MAX(version), 0) + 1 AS v FROM content_draft
                   WHERE project_id=? AND content_type=?""",
                (project_id, str(content_type)),
            ).fetchone()
        return int(row["v"])

    def add_content(self, draft: ContentDraft) -> ContentDraft:
        with database.write_tx(self.db_path) as conn:
            _insert_content(conn, draft)
        return draft

    def add_content_bundle(
        self,
        draft: ContentDraft,
        claims: Sequence[Claim],
        links: Sequence[ClaimSource] = (),
        issues: Sequence[ValidationIssue] = (),
    ) -> None:
        """内容 + 主张 + 来源关联 + 校验问题，一个事务写完。"""
        with database.write_tx(self.db_path) as conn:
            _insert_content(conn, draft)
            for claim in claims:
                _insert_claim(conn, claim)
            for link in links:
                _insert_claim_source(conn, link)
            for issue in issues:
                _insert_issue(conn, issue)

    def get_content(self, content_id: str) -> ContentDraft | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM content_draft WHERE id=?", (content_id,)
            ).fetchone()
        return _content_from_row(row) if row else None

    def latest_content(
        self, project_id: str, content_type: ContentType
    ) -> ContentDraft | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute(
                """SELECT * FROM content_draft WHERE project_id=? AND content_type=?
                   ORDER BY version DESC LIMIT 1""",
                (project_id, str(content_type)),
            ).fetchone()
        return _content_from_row(row) if row else None

    def list_contents(self, project_id: str) -> list[ContentDraft]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM content_draft WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [_content_from_row(row) for row in rows]

    # ── 主张与来源关联 ──────────────────────────────────────────────────
    def add_claim(self, claim: Claim) -> Claim:
        with database.write_tx(self.db_path) as conn:
            _insert_claim(conn, claim)
        return claim

    def get_claim(self, claim_id: str) -> Claim | None:
        with database.read_conn(self.db_path) as conn:
            row = conn.execute("SELECT * FROM claim WHERE id=?", (claim_id,)).fetchone()
            if row is None:
                return None
            links = _links_for(conn, [claim_id])
        return _claim_from_row(row, links.get(claim_id, []))

    def claims_for_content(self, content_id: str) -> list[Claim]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM claim WHERE content_id=? ORDER BY seq", (content_id,)
            ).fetchall()
            links = _links_for(conn, [row["id"] for row in rows])
        return [_claim_from_row(row, links.get(row["id"], [])) for row in rows]

    def set_claim_status(
        self, claim_id: str, status: ReviewStatus, *, note: str | None = None
    ) -> Claim:
        """低层写入口。业务代码请走 `services.review_service.mark_claim()`。"""
        with database.write_tx(self.db_path) as conn:
            row = conn.execute("SELECT * FROM claim WHERE id=?", (claim_id,)).fetchone()
            if row is None:
                raise KeyError(f"主张不存在：{claim_id}")
            if note is None:
                conn.execute(
                    "UPDATE claim SET review_status=?, updated_at=? WHERE id=?",
                    (str(status), to_db_time(utcnow()), claim_id),
                )
            else:
                conn.execute(
                    "UPDATE claim SET review_status=?, reviewer_note=?, updated_at=? WHERE id=?",
                    (str(status), note, to_db_time(utcnow()), claim_id),
                )
            updated = conn.execute("SELECT * FROM claim WHERE id=?", (claim_id,)).fetchone()
            links = _links_for(conn, [claim_id])
        return _claim_from_row(updated, links.get(claim_id, []))

    def add_claim_source(self, link: ClaimSource) -> ClaimSource:
        with database.write_tx(self.db_path) as conn:
            _insert_claim_source(conn, link)
        return link

    def claim_links(self, claim_id: str) -> list[ClaimSource]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM claim_source WHERE claim_id=? ORDER BY source_id", (claim_id,)
            ).fetchall()
        return [_link_from_row(row) for row in rows]

    def pending_claims(
        self, project_id: str, content_type: ContentType, version: int
    ) -> list[sqlite3.Row]:
        """导出前必须附的待核实清单（01 §5.2 的验收查询）。"""
        sql = """SELECT c.seq, c.text, c.claim_kind, c.reviewer_note
                 FROM claim c JOIN content_draft d ON d.id = c.content_id
                 WHERE d.project_id=? AND d.content_type=? AND d.version=?
                   AND c.review_status='needs_review'
                 ORDER BY c.seq"""
        with database.read_conn(self.db_path) as conn:
            return conn.execute(sql, (project_id, str(content_type), version)).fetchall()

    def pending_counts(self, project_id: str) -> dict[str, int]:
        """按 `内容类型@版本` 汇总待核实/已确认/已驳回，供首页与导出页显示。"""
        sql = """SELECT d.content_type || '@' || d.version AS key,
                        SUM(CASE WHEN c.review_status='needs_review' THEN 1 ELSE 0 END) AS pending,
                        SUM(CASE WHEN c.review_status='human_confirmed' THEN 1 ELSE 0 END) AS confirmed,
                        SUM(CASE WHEN c.review_status='rejected' THEN 1 ELSE 0 END) AS rejected,
                        COUNT(c.id) AS total
                 FROM claim c JOIN content_draft d ON d.id = c.content_id
                 WHERE d.project_id=?
                 GROUP BY key ORDER BY key"""
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(sql, (project_id,)).fetchall()
        return {
            row["key"]: {
                "pending": int(row["pending"] or 0),
                "confirmed": int(row["confirmed"] or 0),
                "rejected": int(row["rejected"] or 0),
                "total": int(row["total"] or 0),
            }
            for row in rows
        }

    # ── 校验问题 ────────────────────────────────────────────────────────
    def add_issues(self, issues: Iterable[ValidationIssue]) -> int:
        items = list(issues)
        if not items:
            return 0
        with database.write_tx(self.db_path) as conn:
            for issue in items:
                _insert_issue(conn, issue)
        return len(items)

    def list_issues(self, content_id: str) -> list[ValidationIssue]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM validation_issue WHERE content_id=? ORDER BY created_at, code",
                (content_id,),
            ).fetchall()
        return [_issue_from_row(row) for row in rows]

    # ── 事件流 ──────────────────────────────────────────────────────────
    def add_event(self, event: ReviewEvent) -> ReviewEvent:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO review_event (id, project_id, target_type, target_id,
                       target_version, action, before_status, after_status, before_text,
                       after_text, actor_type, actor_label, note, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    event.id,
                    event.project_id,
                    str(event.target_type),
                    event.target_id,
                    event.target_version,
                    str(event.action),
                    event.before_status,
                    event.after_status,
                    event.before_text,
                    event.after_text,
                    str(event.actor_type),
                    event.actor_label,
                    event.note,
                    to_db_time(event.created_at),
                ),
            )
        return event

    def list_events(self, project_id: str, limit: int = 200) -> list[ReviewEvent]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                """SELECT * FROM review_event WHERE project_id=?
                   ORDER BY created_at DESC, rowid DESC LIMIT ?""",
                (project_id, limit),
            ).fetchall()
        return [_event_from_row(row) for row in rows]

    # ── 导出记录 ────────────────────────────────────────────────────────
    def add_export(self, record: ExportRecord) -> ExportRecord:
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                """INSERT INTO export_record (id, project_id, export_format, file_path,
                       file_sha256, strategy_version, video_version, copy_version, post_version,
                       pending_claim_count, total_claim_count, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.id,
                    record.project_id,
                    str(record.export_format),
                    record.file_path,
                    record.file_sha256,
                    record.strategy_version,
                    record.video_version,
                    record.copy_version,
                    record.post_version,
                    record.pending_claim_count,
                    record.total_claim_count,
                    to_db_time(record.created_at),
                ),
            )
        return record

    def list_exports(self, project_id: str) -> list[ExportRecord]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM export_record WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [_export_from_row(row) for row in rows]


# ── 内部：写入 ──────────────────────────────────────────────────────────
def _insert_content(conn: sqlite3.Connection, draft: ContentDraft) -> None:
    conn.execute(
        """INSERT INTO content_draft (id, project_id, version, content_type, title, body,
               structured_sections, strategy_id, prompt_run_id, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            draft.id,
            draft.project_id,
            draft.version,
            str(draft.content_type),
            draft.title,
            draft.body,
            _dumps(draft.structured_sections),
            draft.strategy_id,
            draft.prompt_run_id,
            to_db_time(draft.created_at),
        ),
    )


def _insert_claim(conn: sqlite3.Connection, claim: Claim) -> None:
    conn.execute(
        """INSERT INTO claim (id, content_id, seq, text, evidence_text, claim_kind,
               review_status, reviewer_note, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (
            claim.id,
            claim.content_id,
            claim.seq,
            claim.text,
            claim.evidence_text,
            str(claim.claim_kind),
            str(claim.review_status),
            claim.reviewer_note,
            to_db_time(claim.created_at),
            to_db_time(claim.updated_at),
        ),
    )


def _insert_claim_source(conn: sqlite3.Connection, link: ClaimSource) -> None:
    conn.execute(
        """INSERT INTO claim_source (claim_id, project_id, source_id, link_status, created_at)
           VALUES (?,?,?,?,?)""",
        (link.claim_id, link.project_id, link.source_id, str(link.link_status), to_db_time(link.created_at)),
    )


def _insert_issue(conn: sqlite3.Connection, issue: ValidationIssue) -> None:
    conn.execute(
        """INSERT INTO validation_issue (id, project_id, content_id, claim_id, code,
               source_id, detail, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (
            issue.id,
            issue.project_id,
            issue.content_id,
            issue.claim_id,
            str(issue.code),
            issue.source_id,
            issue.detail,
            to_db_time(issue.created_at),
        ),
    )


# ── 内部：读取 ──────────────────────────────────────────────────────────
def _dt(value: str) -> datetime:
    return from_db_time(value)


def _links_for(
    conn: sqlite3.Connection, claim_ids: Sequence[str]
) -> dict[str, list[sqlite3.Row]]:
    if not claim_ids:
        return {}
    placeholders = ",".join("?" * len(claim_ids))
    rows = conn.execute(_LINKS_SQL.format(placeholders), tuple(claim_ids)).fetchall()
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(row["claim_id"], []).append(row)
    return grouped


def _project_from_row(row: sqlite3.Row) -> Project:
    return Project(
        id=row["id"],
        name=row["name"],
        project_type=row["project_type"],
        background=row["background"],
        goals=row["goals"],
        audiences=row["audiences"],
        platforms=row["platforms"],
        tone=row["tone"],
        content_constraints=row["content_constraints"],
        created_at=_dt(row["created_at"]),
        updated_at=_dt(row["updated_at"]),
    )


def _source_from_row(row: sqlite3.Row) -> SourceDocument:
    return SourceDocument(
        project_id=row["project_id"],
        source_id=row["source_id"],
        title=row["title"],
        content=row["content"],
        source_type=row["source_type"],
        is_demo_data=bool(row["is_demo_data"]),
        created_at=_dt(row["created_at"]),
    )


def _prompt_run_from_row(row: sqlite3.Row) -> PromptRun:
    return PromptRun(
        id=row["id"],
        project_id=row["project_id"],
        stage=row["stage"],
        prompt_module=row["prompt_module"],
        prompt_version=row["prompt_version"],
        prompt_sha256=row["prompt_sha256"],
        model_name=row["model_name"],
        llm_mode=row["llm_mode"],
        request_hash=row["request_hash"],
        idempotency_key=row["idempotency_key"],
        attempt=row["attempt"],
        status=row["status"],
        error_class=row["error_class"],
        latency_ms=row["latency_ms"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        response_text=row["response_text"],
        created_at=_dt(row["created_at"]),
    )


def _strategy_from_row(row: sqlite3.Row) -> StrategyDraft:
    return StrategyDraft(
        id=row["id"],
        project_id=row["project_id"],
        version=row["version"],
        objective=row["objective"],
        audience_insights=[
            AudienceInsight.model_validate(item)
            for item in _loads(row["audience_insights"], [])
        ],
        key_messages=[KeyMessage.model_validate(item) for item in _loads(row["key_messages"], [])],
        content_pillars=[
            ContentPillar.model_validate(item) for item in _loads(row["content_pillars"], [])
        ],
        channel_plan=[
            ChannelPlanItem.model_validate(item) for item in _loads(row["channel_plan"], [])
        ],
        execution_checklist=[
            ExecutionStep.model_validate(item) for item in _loads(row["execution_checklist"], [])
        ],
        missing_information=list(_loads(row["missing_information"], [])),
        prompt_run_id=row["prompt_run_id"],
        created_at=_dt(row["created_at"]),
    )


def _content_from_row(row: sqlite3.Row) -> ContentDraft:
    return ContentDraft(
        id=row["id"],
        project_id=row["project_id"],
        version=row["version"],
        content_type=row["content_type"],
        title=row["title"],
        body=row["body"],
        structured_sections=_loads(row["structured_sections"], {}),
        strategy_id=row["strategy_id"],
        prompt_run_id=row["prompt_run_id"],
        created_at=_dt(row["created_at"]),
    )


def _claim_from_row(row: sqlite3.Row, links: Sequence[sqlite3.Row]) -> Claim:
    candidates: list[str] = []
    validated: list[str] = []
    for link in links:
        if link["source_id"] not in candidates:
            candidates.append(link["source_id"])
        if link["link_status"] == "validated" and link["source_id"] not in validated:
            validated.append(link["source_id"])
    return Claim(
        id=row["id"],
        content_id=row["content_id"],
        seq=row["seq"],
        text=row["text"],
        evidence_text=row["evidence_text"],
        claim_kind=row["claim_kind"],
        review_status=row["review_status"],
        candidate_source_ids=candidates,
        validated_source_ids=validated,
        reviewer_note=row["reviewer_note"],
        created_at=_dt(row["created_at"]),
        updated_at=_dt(row["updated_at"]),
    )


def _link_from_row(row: sqlite3.Row) -> ClaimSource:
    return ClaimSource(
        claim_id=row["claim_id"],
        project_id=row["project_id"],
        source_id=row["source_id"],
        link_status=row["link_status"],
        created_at=_dt(row["created_at"]),
    )


def _issue_from_row(row: sqlite3.Row) -> ValidationIssue:
    return ValidationIssue(
        id=row["id"],
        project_id=row["project_id"],
        content_id=row["content_id"],
        claim_id=row["claim_id"],
        code=row["code"],
        source_id=row["source_id"],
        detail=row["detail"],
        created_at=_dt(row["created_at"]),
    )


def _event_from_row(row: sqlite3.Row) -> ReviewEvent:
    return ReviewEvent(
        id=row["id"],
        project_id=row["project_id"],
        target_type=row["target_type"],
        target_id=row["target_id"],
        target_version=row["target_version"],
        action=row["action"],
        before_status=row["before_status"],
        after_status=row["after_status"],
        before_text=row["before_text"],
        after_text=row["after_text"],
        actor_type=row["actor_type"],
        actor_label=row["actor_label"],
        note=row["note"],
        created_at=_dt(row["created_at"]),
    )


def _export_from_row(row: sqlite3.Row) -> ExportRecord:
    return ExportRecord(
        id=row["id"],
        project_id=row["project_id"],
        export_format=row["export_format"],
        file_path=row["file_path"],
        file_sha256=row["file_sha256"],
        strategy_version=row["strategy_version"],
        video_version=row["video_version"],
        copy_version=row["copy_version"],
        post_version=row["post_version"],
        pending_claim_count=row["pending_claim_count"],
        total_claim_count=row["total_claim_count"],
        created_at=_dt(row["created_at"]),
    )
