"""S-10：`reset_data.py --db` 不能顺手清掉一个陌生数据库。"""

from __future__ import annotations

import sqlite3

import pytest

from scripts import reset_data


def _foreign_db(path):
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES ('别人的数据')")
        conn.commit()
    finally:
        conn.close()
    return path


def test_指向陌生数据库时拒绝清理且不动数据(tmp_path) -> None:
    foreign = _foreign_db(tmp_path / "other.db")

    with pytest.raises(SystemExit) as excinfo:
        reset_data.main(["--db", str(foreign), "--yes"])

    assert "不是 CreatorFlow 的数据库" in str(excinfo.value)
    conn = sqlite3.connect(foreign)
    try:
        rows = conn.execute("SELECT body FROM notes").fetchall()
    finally:
        conn.close()
    assert rows == [("别人的数据",)]


def test_指向非_sqlite_文件时给出中文原因(tmp_path) -> None:
    junk = tmp_path / "notes.txt"
    junk.write_text("not a database", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        reset_data.main(["--db", str(junk), "--yes"])

    assert "不是可读的 SQLite 数据库" in str(excinfo.value)


def test_清理CreatorFlow库时只留空表(tmp_path, settings, db_path) -> None:
    from storage.repository import Repository
    from tests.factories import make_project, make_source

    repository = Repository(db_path)
    project = make_project()
    repository.create_project(project)
    make_source(project.id)
    assert len(repository.list_projects()) == 1

    code = reset_data.main(["--db", str(db_path), "--yes"])

    assert code == 0
    assert repository.list_projects() == []
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()
    assert "project" in tables and "source_document" in tables
