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
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from core.enums import ActorType, ContentType, EventAction, ReviewStatus, TargetType
from core.ids import from_db_time, new_id, to_db_time, utcnow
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


class SourceUpdateResult(SourceDocument):
    """`update_source()` 的返回值：最新资料 + 本次退回待核实的主张条数。

    为什么是子类而不是裸 `int`：既有调用方（UI、回归用例）把返回值当
    `SourceDocument` 用（`updated.content`），只返条数会静默打断它们；
    继承后"读新正文"与"读重置条数"两件事同时成立，语义上仍是返回条数。
    """

    reset_claim_count: int = 0


# 资料正文被改后，写进主张备注的那句话：说明"为什么退回"，不替人做判断。
SOURCE_REVISED_NOTE = "来源已修订，需重新核实"

# 版本号冲突的重试上限：正常并发一两轮就能排上，5 次已是"反复被抢先"的异常信号。
VERSION_RETRY_LIMIT = 5


def _append_review_note(existing: str, addition: str) -> str:
    """把系统说明**追加**在旧备注后面，绝不覆盖人写的那句话。"""
    base = (existing or "").strip()
    return addition if not base else f"{base}｜{addition}"


def _is_version_conflict(exc: sqlite3.IntegrityError, table: str) -> bool:
    """只认「同一项目里版本号撞车」这一种 UNIQUE 冲突。

    其它完整性错误（空白主张、重复 seq、未知外键……）必须原样抛出去——
    重试它们只会把真正的数据错误拖成静默失败。
    """
    return f"UNIQUE constraint failed: {table}." in str(exc)


def _next_strategy_version_raw(db_path: Path, project_id: str) -> int:
    """库里当下的最大策略版本 +1。重试用它，避免再问一次可能已过期的方法（同 F-04）。"""
    with database.read_conn(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM strategy_draft WHERE project_id=?",
            (project_id,),
        ).fetchone()
    return int(row["v"])


def _insert_strategy(conn: sqlite3.Connection, draft: StrategyDraft) -> None:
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


def _next_content_version_raw(
    db_path: Path | str, project_id: str, content_type: ContentType
) -> int:
    """直接问库：下一版内容版本号。

    重试路径刻意不走 `next_content_version()`：它读到的可能已经是被抢先事务
    读旧的快照，再问一次仍会撞同一个版本号。
    """
    with database.read_conn(db_path) as conn:
        row = conn.execute(
            """SELECT COALESCE(MAX(version), 0) + 1 AS v FROM content_draft
               WHERE project_id=? AND content_type=?""",
            (project_id, str(content_type)),
        ).fetchone()
    return int(row["v"])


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
    ) -> SourceUpdateResult | None:
        """改标题/正文，返回最新资料与本次退回待核实的主张条数。

        为什么改内容要动两处：
        - `claim_source` 记的是"这句主张引用过这条资料"，正文一改，原来的关联
          就可能不再成立，所以删掉 `link_status='validated'` 的关联，让它们
          在下一次校验时重新走一遍来源校验；
        - 只删关联不够：已 `human_confirmed` / `rejected` 的主张会继续挂着人给的
          旧结论（F-05）。支持它的证据变了，结论就该失效——退回 `needs_review`，
          并在 `reviewer_note` 里**追加**（不覆盖人写的话）一句说明，每条各写一条
          `review_event` 留痕。
        两件事在同一个事务里做：要么都生效，要么都不生效。
        """
        current = self.get_source(project_id, source_id)
        if current is None:
            return None
        new_title = current.title if title is None else title
        new_content = current.content if content is None else content
        content_changed = new_content != current.content
        reset_claim_ids: list[str] = []
        with database.write_tx(self.db_path) as conn:
            conn.execute(
                "UPDATE source_document SET title=?, content=? WHERE project_id=? AND source_id=?",
                (new_title, new_content, project_id, source_id),
            )
            if content_changed:
                now = utcnow()
                affected = conn.execute(
                    """SELECT DISTINCT c.id AS claim_id, c.review_status AS before_status,
                              c.reviewer_note AS old_note, d.version AS content_version
                       FROM claim c
                       JOIN content_draft d ON d.id = c.content_id
                       JOIN claim_source cs ON cs.claim_id = c.id
                       WHERE cs.project_id=? AND cs.source_id=?
                         AND cs.link_status IN ('candidate', 'validated')
                         AND c.review_status <> 'needs_review'""",
                    (project_id, source_id),
                ).fetchall()
                for row in affected:
                    conn.execute(
                        """UPDATE claim
                           SET review_status='needs_review', reviewer_note=?, updated_at=?
                           WHERE id=?""",
                        (
                            _append_review_note(row["old_note"], SOURCE_REVISED_NOTE),
                            to_db_time(now),
                            row["claim_id"],
                        ),
                    )
                    _insert_event(
                        conn,
                        ReviewEvent(
                            id=new_id("review"),
                            project_id=project_id,
                            target_type=TargetType.claim,
                            target_id=row["claim_id"],
                            target_version=row["content_version"],
                            action=EventAction.edited,
                            before_status=row["before_status"],
                            after_status=str(ReviewStatus.needs_review),
                            actor_type=ActorType.system,
                            actor_label="system",
                            note=f"来源 {source_id} 正文已修订",
                            created_at=now,
                        ),
                    )
                    reset_claim_ids.append(row["claim_id"])
                conn.execute(
                    """DELETE FROM claim_source
                       WHERE project_id=? AND source_id=? AND link_status='validated'""",
                    (project_id, source_id),
                )
        updated = self.get_source(project_id, source_id)
        if updated is None:  # pragma: no cover - 刚写完不可能消失
            return None
        return SourceUpdateResult(**updated.model_dump(), reset_claim_count=len(reset_claim_ids))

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
        """插入一版策略；版本号撞 UNIQUE 就按库里当下最大值 +1 重试，返回实际落库的那一版。

        与 `_insert_content_retrying` 同一策略（F-04）：`next_strategy_version()` 与 INSERT
        分属两个事务，两个窗口同时点「生成」会算出同一个版本号。只重试版本冲突，
        别的完整性错误原样抛出。
        """
        candidate = draft
        last_error: sqlite3.IntegrityError | None = None
        for _ in range(VERSION_RETRY_LIMIT + 1):
            try:
                with database.write_tx(self.db_path) as conn:
                    _insert_strategy(conn, candidate)
                return candidate
            except sqlite3.IntegrityError as exc:
                if not _is_version_conflict(exc, "strategy_draft"):
                    raise
                last_error = exc
                candidate = candidate.model_copy(
                    update={
                        "version": _next_strategy_version_raw(
                            self.db_path, candidate.project_id
                        )
                    }
                )
        assert last_error is not None
        raise last_error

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
        return _next_content_version_raw(self.db_path, project_id, content_type)

    def add_content(self, draft: ContentDraft) -> ContentDraft:
        return self._insert_content_retrying(draft)

    def add_content_bundle(
        self,
        draft: ContentDraft,
        claims: Sequence[Claim],
        links: Sequence[ClaimSource] = (),
        issues: Sequence[ValidationIssue] = (),
    ) -> ContentDraft:
        """内容 + 主张 + 来源关联 + 校验问题，一个事务写完，返回实际落库的那一版。

        为什么整包重试：版本号撞车时只重插内容会留下"内容 v2、主张还在旧内容下"
        的半套数据（F-04）——内容与它附带的主张/关联/问题必须同生共死。
        """

        def _write_extra(conn: sqlite3.Connection) -> None:
            for claim in claims:
                _insert_claim(conn, claim)
            for link in links:
                _insert_claim_source(conn, link)
            for issue in issues:
                _insert_issue(conn, issue)

        return self._insert_content_retrying(draft, _write_extra)

    def add_claims(
        self,
        claims: Sequence[Claim],
        links: Sequence[ClaimSource] = (),
    ) -> list[Claim]:
        """给已有内容追加主张（编辑后重新抽取用），整批一个事务。

        候选来源编号存在 `claim_source` 里（claim 表本身没有候选列），
        所以 links 与 claims 必须一起落库，否则重读时候选来源会"消失"。
        """
        with database.write_tx(self.db_path) as conn:
            for claim in claims:
                _insert_claim(conn, claim)
            for link in links:
                _insert_claim_source(conn, link)
        return list(claims)

    def _insert_content_retrying(
        self,
        draft: ContentDraft,
        write_extra: Callable[[sqlite3.Connection], None] | None = None,
    ) -> ContentDraft:
        """插入一版内容；版本号撞 UNIQUE 就重算重试，返回实际落库的那一版。

        为什么需要重试（F-04）：`next_content_version()` 与 INSERT 分属两个事务，
        两个窗口/两个进程可能同时读到同一个版本号，后插入的一方会撞
        `UNIQUE (project_id, content_type, version)` 并抛 `sqlite3.IntegrityError`。
        重试时用**库里当下的最大值 +1**，而不是再问一次 `next_content_version()`：
        它可能已经被抢先的事务读旧了（测试也正好用 monkeypatch 卡住它）。
        只重试版本冲突；别的完整性错误是真正的数据错误，原样抛出去。
        """
        candidate = draft
        last_error: sqlite3.IntegrityError | None = None
        for _ in range(VERSION_RETRY_LIMIT + 1):
            try:
                with database.write_tx(self.db_path) as conn:
                    _insert_content(conn, candidate)
                    if write_extra is not None:
                        write_extra(conn)
                return candidate
            except sqlite3.IntegrityError as exc:
                if not _is_version_conflict(exc, "content_draft"):
                    raise
                last_error = exc
                candidate = candidate.model_copy(
                    update={
                        "version": _next_content_version_raw(
                            self.db_path, candidate.project_id, candidate.content_type
                        )
                    }
                )
        assert last_error is not None
        raise last_error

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
            _insert_event(conn, event)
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



# ── 信息图谱：已人工确认的说法 + 它们之间的连接 ────────────────────────
    def replace_info_graph(
        self,
        project_id: str,
        nodes: Sequence[dict[str, Any]],
        edges: Sequence[dict[str, Any]],
    ) -> tuple[int, int]:
        """重建图谱节点与同源规则边，但**保住人工/模型产出的东西**。

        为什么不是纯整建：model 边是模型判过一次的结果，hit_count 是"被看过几次"，
        两者都不可再生成。整表删掉等于把用户已经看过的图和痕迹一起抹了。
        所以：记下旧的 model 边与 hit_count → 重建节点与规则边 → 把两端还活着
        的 model 边和 hit_count 写回去。
        """
        now = to_db_time(utcnow())
        with database.write_tx(self.db_path) as conn:
            keep_edges = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM info_edge WHERE project_id=? AND origin<>'rule'",
                    (project_id,),
                ).fetchall()
            ]
            keep_hits = {
                row["id"]: int(row["hit_count"] or 0)
                for row in conn.execute(
                    "SELECT id, hit_count FROM info_node WHERE project_id=?",
                    (project_id,),
                ).fetchall()
            }
            conn.execute("DELETE FROM info_edge WHERE project_id=?", (project_id,))
            conn.execute("DELETE FROM info_node WHERE project_id=?", (project_id,))
            for node in nodes:
                conn.execute(
                    """INSERT INTO info_node (id, project_id, claim_id, source_id, text, kind,
                           hit_count, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        node["id"],
                        project_id,
                        node.get("claim_id"),
                        node.get("source_id", ""),
                        node["text"],
                        node.get("kind", "factual"),
                        max(int(node.get("hit_count", 0)), keep_hits.get(node["id"], 0)),
                        now,
                        now,
                    ),
                )
            for edge in edges:
                conn.execute(
                    """INSERT INTO info_edge (id, project_id, from_node, to_node, relation,
                           weight, origin, note, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        edge["id"],
                        project_id,
                        edge["from_node"],
                        edge["to_node"],
                        edge.get("relation", "related"),
                        float(edge.get("weight", 0.5)),
                        edge.get("origin", "rule"),
                        edge.get("note", ""),
                        now,
                    ),
                )
            live = {node["id"] for node in nodes}
            restored = 0
            for edge in keep_edges:
                if edge["from_node"] not in live or edge["to_node"] not in live:
                    continue
                conn.execute(
                    """INSERT OR IGNORE INTO info_edge
                           (id, project_id, from_node, to_node, relation, weight, origin, note, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        edge["id"],
                        project_id,
                        edge["from_node"],
                        edge["to_node"],
                        edge["relation"],
                        float(edge["weight"]),
                        edge["origin"],
                        edge.get("note", ""),
                        edge["created_at"] or now,
                    ),
                )
                restored += 1
        return len(nodes), len(edges) + restored

    def list_info_nodes(self, project_id: str) -> list[dict[str, Any]]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM info_node WHERE project_id=? ORDER BY created_at, id",
                (project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_info_edges(self, project_id: str) -> list[dict[str, Any]]:
        with database.read_conn(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM info_edge WHERE project_id=? ORDER BY created_at, id",
                (project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_info_embeddings(self, project_id: str, vectors: dict[str, bytes]) -> int:
        """把节点向量写回 info_node.embedding；只更新传进来的那几个点。"""
        if not vectors:
            return 0
        with database.write_tx(self.db_path) as conn:
            conn.executemany(
                "UPDATE info_node SET embedding=? WHERE project_id=? AND id=?",
                [(blob, project_id, node_id) for node_id, blob in vectors.items()],
            )
        return len(vectors)

    def bump_info_hits(self, node_ids: Sequence[str]) -> int:
        """被查询命中的节点计一次引用——图谱要能看出"哪几条真被人用过"。"""
        if not node_ids:
            return 0
        now = to_db_time(utcnow())
        with database.write_tx(self.db_path) as conn:
            conn.executemany(
                "UPDATE info_node SET hit_count=hit_count+1, updated_at=? WHERE id=?",
                [(now, node_id) for node_id in node_ids],
            )
        return len(node_ids)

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


def _insert_event(conn: sqlite3.Connection, event: ReviewEvent) -> None:
    """写一条审计事件；抽出来是为了和业务写入共用同一个事务（F-05 要一起提交）。"""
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

