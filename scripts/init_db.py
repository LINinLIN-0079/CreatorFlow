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
    parser = argparse.ArgumentParser(description="初始化 CreatorFlow 数据库")
    parser.add_argument("--db", default=None, help="数据库路径（默认取配置里的 DB_PATH）")
    args = parser.parse_args(argv)

    # 先解析参数再读配置（审计：--help 也要求配置合法，且 --db 不必依赖 .env）。
    db_path = Path(args.db) if args.db else load_settings().db_path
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
