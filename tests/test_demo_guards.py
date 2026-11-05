"""F-23：会整库重建的脚本，默认不能悄悄删掉已经存在的数据库。"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _seed_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE project (id TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO project VALUES ('keep-me')")
    conn.commit()
    conn.close()


def _rows(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("SELECT count(*) FROM project").fetchone()[0])
    finally:
        conn.close()


def test_demo_generate_默认不重建已存在的库(tmp_path: Path) -> None:
    db = tmp_path / "demo.db"
    _seed_db(db)

    done = subprocess.run(
        [sys.executable, "scripts/demo_generate.py", "--db", str(db)],
        cwd=ROOT,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )

    assert done.returncode == 1, done.stderr.decode("utf-8", "replace")
    assert _rows(db) == 1
    assert b"--force" in done.stdout


def test_eval_run_默认不重建已存在的库(tmp_path: Path) -> None:
    db = tmp_path / "eval.db"
    _seed_db(db)

    done = subprocess.run(
        [sys.executable, "scripts/eval_run.py", "--db", str(db)],
        cwd=ROOT,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )

    assert done.returncode == 1, done.stderr.decode("utf-8", "replace")
    assert _rows(db) == 1
    assert b"--force" in done.stdout
