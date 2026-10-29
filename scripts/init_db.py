"""建库脚本：`uv run python scripts/init_db.py [--db PATH]`。

幂等：已经建好的库只报告版本，不会重建、不会清数据。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from storage import database  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="初始化 CreatorFlow 数据库")
    parser.add_argument("--db", default=str(settings.db_path), help="数据库路径")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    version = database.init_db(db_path)
    with database.read_conn(db_path) as conn:
        tables = database.table_names(conn)
    expected = set(database.TABLE_NAMES)
    missing = expected - set(tables)
    print(f"数据库：{db_path}")
    print(f"schema_version={version}  表数量={len(tables)}")
    print("表：" + "、".join(tables))
    if missing:
        print(f"[FAIL] 缺少表：{'、'.join(sorted(missing))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
