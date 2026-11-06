"""storage/ 的契约测试（对应 02 的 STOR 组）。

一半在验证"能存能取"，另一半在验证**数据库自己也会拦**：外键、CHECK、UNIQUE
不是摆设，即使上层代码漏了校验，脏数据也进不去。
"""

from __future__ import annotations

import sqlite3

import pytest

from core.enums import (
    ActorType,
    ContentType,
    EventAction,
    IssueCode,
    LinkStatus,
    ReviewStatus,
    Stage,
    TargetType,
)
from core.ids import new_id, to_db_time, utcnow
from storage import database
from storage.repository import Repository
from tests.factories import (
    make_claim,
    make_content,
    make_event,
    make_export,
    make_issue,
    make_link,
    make_project,
    make_prompt_run,
    make_source,
    make_strategy,
)


def _insert_project(conn: sqlite3.Connection, name: str = "项目") -> str:
    project_id = new_id("project")
    now = to_db_time(utcnow())
    conn.execute(
        """INSERT INTO project (id, name, project_type, created_at, updated_at)
           VALUES (?,?,?,?,?)""",
        (project_id, name, "other", now, now),
    )
    return project_id


def test_stor01_init_creates_all_tables_and_version(db_path) -> None:
    with database.read_conn(db_path) as conn:
        tables = set(database.table_names(conn))
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert tables == set(database.TABLE_NAMES)
    assert len(tables) == 12
    assert version == database.SCHEMA_VERSION
    # 幂等：再跑一次不会报错、不会清数据
    assert database.init_db(db_path) == database.SCHEMA_VERSION


def test_stor02_pragmas_are_enforced(db_path) -> None:
    with database.read_conn(db_path) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_stor03_project_name_check_blocks_blank(db_path) -> None:
    with database.write_tx(db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            _insert_project(conn, name="   ")


def test_stor04_claim_review_status_whitelist_enforced(db_path, repo) -> None:
    project = repo.create_project(make_project())
    content = repo.add_content(make_content(project.id))
    with pytest.raises(sqlite3.IntegrityError):
        with database.write_tx(db_path) as conn:
            now = to_db_time(utcnow())
            conn.execute(
                """INSERT INTO claim (id, content_id, seq, text, review_status, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (new_id("claim"), content.id, 1, "x", "approved", now, now),
            )


def test_stor05_source_requires_existing_project(db_path) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        with database.write_tx(db_path) as conn:
            conn.execute(
                """INSERT INTO source_document
                       (project_id, source_id, title, content, created_at)
                   VALUES (?,?,?,?,?)""",
                (new_id("project"), "S1", "标题", "正文", to_db_time(utcnow())),
            )


def test_stor06_claim_source_composite_fk_blocks_unknown_source(db_path, repo) -> None:
    project = repo.create_project(make_project())
    content = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(content.id))
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_claim_source(make_link(claim.id, project.id, source_id="S404"))


def test_stor07_strategy_version_is_unique_and_advances(db_path, repo) -> None:
    project = repo.create_project(make_project())
    assert repo.next_strategy_version(project.id) == 1
    repo.add_strategy(make_strategy(project.id, version=1))
    assert repo.next_strategy_version(project.id) == 2
    repo.add_strategy(make_strategy(project.id, version=2))
    # 版本号被抢不再炸 IntegrityError，而是自动顺延到下一版（F-04 的策略侧）。
    stored = repo.add_strategy(make_strategy(project.id, version=2))
    assert stored.version == 3
    assert [s.version for s in repo.list_strategies(project.id)] == [3, 2, 1]


def test_stor17_策略版本冲突时自动重算版本(repo, monkeypatch) -> None:
    project = repo.create_project(make_project())
    repo.add_strategy(make_strategy(project.id, version=1))
    monkeypatch.setattr(repo, "next_strategy_version", lambda *args, **kwargs: 1)

    stored = repo.add_strategy(make_strategy(project.id, version=1))

    assert stored.version == 2
    assert repo.list_strategies(project.id)[0].version == 2


def test_stor08_bundle_is_atomic_and_pending_query_matches_spec(db_path, repo) -> None:
    project = repo.create_project(make_project())
    source = repo.add_source(make_source(project.id))
    content = make_content(project.id)
    claims = [make_claim(content.id, seq=n, text=f"主张{n}") for n in (1, 2, 3)]
    links = [make_link(claim.id, project.id, source.source_id) for claim in claims]
    issues = [make_issue(project.id, content.id, IssueCode.claim_without_source)]
    repo.add_content_bundle(content, claims, links, issues)

    stored = repo.claims_for_content(content.id)
    assert [c.seq for c in stored] == [1, 2, 3]
    assert all(c.candidate_source_ids == [source.source_id] for c in stored)
    assert all(c.validated_source_ids == [source.source_id] for c in stored)
    assert all(c.review_status is ReviewStatus.needs_review for c in stored)

    repo.set_claim_status(claims[1].id, ReviewStatus.human_confirmed, note="与官网一致")
    rows = repo.pending_claims(project.id, ContentType.social_post, 1)
    assert [r["seq"] for r in rows] == [1, 3], "待核实清单必须按 seq 升序且只含 needs_review"
    assert rows[0]["text"] == "主张1"

    counts = repo.pending_counts(project.id)["social_post@1"]
    assert counts == {"pending": 2, "confirmed": 1, "rejected": 0, "total": 3}
    assert len(repo.list_issues(content.id)) == 1


def test_stor09_deleting_project_cascades_children(db_path, repo) -> None:
    project = repo.create_project(make_project())
    source = repo.add_source(make_source(project.id))
    content = make_content(project.id)
    claim = make_claim(content.id)
    repo.add_content_bundle(content, [claim], [make_link(claim.id, project.id, source.source_id)])
    repo.add_event(make_event(project.id, target_id=claim.id))
    repo.add_export(make_export(project.id))

    with database.write_tx(db_path) as conn:
        conn.execute("DELETE FROM project WHERE id=?", (project.id,))

    with database.read_conn(db_path) as conn:
        for table in database.TABLE_NAMES:
            if table == "project":
                continue
            leftover = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert leftover == 0, f"{table} 未随项目级联清理"
    assert repo.get_project(project.id) is None


def test_stor10_prompt_run_unique_key_and_attempt(db_path, repo) -> None:
    project = repo.create_project(make_project())
    repo.add_prompt_run(make_prompt_run(project.id, idempotency_key="k1", attempt=1))
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_prompt_run(make_prompt_run(project.id, idempotency_key="k1", attempt=1))
    retry = repo.add_prompt_run(make_prompt_run(project.id, idempotency_key="k1", attempt=2))
    assert repo.get_prompt_run(retry.id).attempt == 2


def test_stor11_claim_source_primary_key_prevents_duplicate_links(db_path, repo) -> None:
    project = repo.create_project(make_project())
    source = repo.add_source(make_source(project.id))
    content = repo.add_content(make_content(project.id))
    claim = repo.add_claim(make_claim(content.id))
    repo.add_claim_source(make_link(claim.id, project.id, source.source_id))
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_claim_source(make_link(claim.id, project.id, source.source_id))


def test_stor12_repository_roundtrip_preserves_fields(db_path, repo) -> None:
    project = repo.create_project(make_project(name="  红叶节传播方案  "))
    assert project.name == "红叶节传播方案"
    assert repo.get_project(project.id).project_type is project.project_type

    source = repo.add_source(make_source(project.id, source_id="S1", is_demo_data=True))
    loaded = repo.get_source(project.id, source.source_id)
    assert loaded is not None and loaded.is_demo_data is True
    assert repo.source_ids(project.id) == {"S1"}

    video = make_content(project.id, content_type=ContentType.short_video_script)
    repo.add_content(video)
    assert repo.next_content_version(project.id, ContentType.short_video_script) == 2
    assert repo.next_content_version(project.id, ContentType.social_post) == 1
    assert repo.get_content(video.id).structured_sections["shots"][0]["no"] == 1

    run = repo.add_prompt_run(
        make_prompt_run(project.id, stage=Stage.content, status="failed", error_class="TIMEOUT")
    )
    assert repo.get_prompt_run(run.id).error_class == "TIMEOUT"

    event = repo.add_event(
        make_event(
            project.id,
            target_type=TargetType.claim,
            action=EventAction.marked_reviewed,
            actor_type=ActorType.human,
            after_status=ReviewStatus.human_confirmed,
            actor_label="本人",
        )
    )
    assert repo.list_events(project.id)[0].id == event.id
    assert repo.list_events(project.id)[0].actor_label == "本人"


# ── F-04：版本号撞车时内部重算重试，而不是把 sqlite3.IntegrityError 抛给用户 ──
def test_stor13_内容版本冲突时整包重试落成v2(repo, monkeypatch) -> None:
    """模拟两个窗口同时算出版本 1：后写的一方应该自动排到 v2，且主张一起落库。"""
    project = repo.create_project(make_project())
    repo.add_content(make_content(project.id, version=1))
    monkeypatch.setattr(repo, "next_content_version", lambda *args, **kwargs: 1)

    draft = make_content(project.id, version=1)
    claim = make_claim(draft.id)
    stored = repo.add_content_bundle(draft, [claim], [])

    assert stored.version == 2
    assert repo.get_content(draft.id).version == 2
    assert repo.get_claim(claim.id) is not None


def test_stor14_add_content版本冲突时自动重算版本(repo, monkeypatch) -> None:
    project = repo.create_project(make_project())
    repo.add_content(make_content(project.id, version=1))
    monkeypatch.setattr(repo, "next_content_version", lambda *args, **kwargs: 1)

    draft = make_content(project.id, version=1)
    stored = repo.add_content(draft)

    assert stored.version == 2
    assert repo.get_content(draft.id).version == 2


def test_stor15_非版本冲突仍原样抛IntegrityError(repo, monkeypatch) -> None:
    """重试只认版本 UNIQUE：主张重复 seq 这种真数据错误必须继续炸出来。"""
    project = repo.create_project(make_project())
    repo.add_content(make_content(project.id, version=1))
    monkeypatch.setattr(repo, "next_content_version", lambda *args, **kwargs: 1)

    draft = make_content(project.id, version=1)
    with pytest.raises(sqlite3.IntegrityError):
        repo.add_content_bundle(
            draft,
            [make_claim(draft.id, seq=1), make_claim(draft.id, seq=1)],
            [],
        )

    # 整包回滚：内容也不该留下一半。
    assert repo.get_content(draft.id) is None


def test_stor16_连续被抢先超过上限后放弃(repo, monkeypatch) -> None:
    """版本号一直被抢：有限次后把最后一个 IntegrityError 抛出来，不无限重试。"""
    project = repo.create_project(make_project())
    repo.add_content(make_content(project.id, version=1))
    monkeypatch.setattr(repo, "next_content_version", lambda *args, **kwargs: 1)
    monkeypatch.setattr("storage.repository._next_content_version_raw", lambda *args, **kwargs: 1)

    with pytest.raises(sqlite3.IntegrityError):
        repo.add_content(make_content(project.id, version=1))
