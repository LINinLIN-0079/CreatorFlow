"""清空测试/演示数据（收尾用）。

用途：把 `data/creatorflow.db` 里所有项目连同其资料、策略、内容、主张、
审核记录、导出记录一并删掉，回到"空工作台"状态，交给评审或录屏时从零开始。

不删的东西：空表结构、`examples/` 里的三份演示 JSON（那是"可载入的示例"，
不是占位数据——用户想用时再点「载入」）。默认连 `exports/` 里的历史导出文件一起删，
用 `--keep-exports` 保留。

用法：
    uv run python scripts/reset_data.py            # 会先问一次
    uv run python scripts/reset_data.py --yes      # 不问，直接删
    uv run python scripts/reset_data.py --keep-exports
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from storage import database  # noqa: E402

# 显式按依赖顺序删，不依赖 PRAGMA foreign_keys 是否被打开。
DELETE_ORDER = (
    "validation_issue",
    "review_event",
    "export_record",
    "claim_source",
    "claim",
    "content_draft",
    "strategy_draft",
    "prompt_run",
    "source_document",
    "project",
)


def wipe(db_path: Path, *, keep_exports: bool, export_dir: Path) -> dict[str, int]:
    database.init_db(db_path)
    conn: sqlite3.Connection = database.connect(db_path)
    deleted: dict[str, int] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in DELETE_ORDER:
            before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            conn.execute(f"DELETE FROM {table}")
            deleted[table] = int(before)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    if not keep_exports and export_dir.exists():
        for path in export_dir.glob("*.md"):
            path.unlink(missing_ok=True)

    return deleted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清空 CreatorFlow 的测试/演示项目数据")
    parser.add_argument("--db", default=None, help="数据库路径（默认取配置里的 DB_PATH）")
    parser.add_argument("--keep-exports", action="store_true", help="保留 exports/ 里的历史导出文件")
    parser.add_argument("--yes", action="store_true", help="不再逐个确认")
    args = parser.parse_args(argv)

    settings = load_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    if not db_path.exists():
        print(f"数据库不存在：{db_path}（已经是空的，无需清理）")
        return 0

    print(f"数据库：{db_path}")
    print(f"导出目录：{settings.export_dir}（{'保留' if args.keep_exports else '一并清空'}）")
    if not args.yes:
        answer = input("这会删除所有项目及其资料/内容/审核记录，确认继续？[y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("已取消。")
            return 1

    deleted = wipe(db_path, keep_exports=args.keep_exports, export_dir=Path(settings.export_dir))
    for table, count in deleted.items():
        if count:
            print(f"  - {table}: 删除 {count} 行")
    print("完成：工作台已清空，剩下一张空表结构。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
