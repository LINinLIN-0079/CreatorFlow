"""把 examples/*.json 灌进本地库，供演示、人工检查与后续生成使用。

    uv run python scripts/seed_examples.py            # 全部三个示例
    uv run python scripts/seed_examples.py --key local_tourism
    uv run python scripts/seed_examples.py --db build/seed.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from services.example_service import (  # noqa: E402
    ExampleError,
    example_keys,
    list_examples,
    load_into_repo,
)
from storage.database import init_db  # noqa: E402
from storage.repository import Repository  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把示例资料灌入本地 SQLite")
    parser.add_argument("--db", default=None, help="库文件路径（默认取 CREATORFLOW_DB_PATH）")
    parser.add_argument("--key", default=None, help=f"只灌某一个示例：{'、'.join(example_keys())}")
    args = parser.parse_args(argv)

    settings = load_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    init_db(db_path)
    repo = Repository(db_path)

    if args.key:
        try:
            specs = [spec for spec in list_examples() if spec.key == args.key]
        except ExampleError as exc:
            print(f"示例加载失败：{exc}")
            return 1
        if not specs:
            print(f"找不到示例 {args.key}，可用：{'、'.join(example_keys())}")
            return 1
    else:
        try:
            specs = list_examples()
        except ExampleError as exc:
            print(f"示例加载失败：{exc}")
            return 1

    print(f"库：{db_path}")
    existing = {project.name for project in repo.list_projects()}
    created = 0
    for spec in specs:
        # 同名项目视为已灌过：重复执行不该产生一堆重复项目
        if spec.project.name in existing:
            print(f"跳过 {spec.key}：已存在同名项目「{spec.project.name}」")
            continue
        project = load_into_repo(spec, repo)
        created += 1
        print(
            f"已灌入 {spec.key}：{project.id}  {project.name}  "
            f"资料 {len(spec.sources)} 条（is_demo_data=1）"
        )

    print(f"完成：新建 {created} 个项目，跳过 {len(specs) - created} 个；库内项目共 {len(repo.list_projects())} 个")
    print("提醒：这些是演示用虚构资料，对外展示与导出必须标注「演示数据」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
