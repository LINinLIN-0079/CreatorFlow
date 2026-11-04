"""把 `examples/it_cases/*.json` 灌进本地库：IT 企业客户案例的三种材料状态。

为什么单独一个脚本，而不是塞进 `examples/`：

`examples/` 里的三个文件是被测试钉住契约的"三场景示例"（见 tests/test_examples.py，
它断言示例集合恰好是那三个，且 `project_type` 必须等于文件名）。IT 客户案例不是第四个"场景"，
而是**同一套流程的三种材料状态**：依据齐全 / 材料冲突 / 资料缺失。
把它们塞进 `examples/` 会让那条契约语义变脏，所以放子目录、单独灌库。

    python scripts/seed_it_cases.py                       # 三个都灌
    python scripts/seed_it_cases.py --key it_case_conflict
    python scripts/seed_it_cases.py --db build/seed.db

灌完在界面的项目下拉框里能看到「IT 客户案例 · …（模拟）」三个项目，
项目类型统一记为「其他」——因为它们的差别在材料，不在行业。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from core.enums import ProjectType  # noqa: E402
from core.ids import new_id, utcnow  # noqa: E402
from core.schemas import Project, SourceDocument  # noqa: E402
from services.example_service import (  # noqa: E402
    REQUIRED_PROJECT_KEYS,
    REQUIRED_SOURCE_KEYS,
)
from storage.database import init_db  # noqa: E402
from storage.repository import Repository  # noqa: E402

CASES_DIR = ROOT / "examples" / "it_cases"


class CaseError(RuntimeError):
    """案例文件不合规；消息直接给人看。"""


def _require(mapping: object, keys: frozenset[str], *, where: str, path: Path) -> dict:
    if not isinstance(mapping, dict):
        raise CaseError(f"{path.name} 的 {where} 必须是对象")
    missing = sorted(keys - mapping.keys())
    if missing:
        raise CaseError(f"{path.name} 的 {where} 缺少字段 {'、'.join(missing)}")
    return mapping


def case_paths() -> list[Path]:
    if not CASES_DIR.is_dir():
        return []
    return sorted(CASES_DIR.glob("*.json"))


def case_keys() -> list[str]:
    return [path.stem for path in case_paths()]


def load_case(key: str) -> tuple[Project, list[SourceDocument]]:
    path = CASES_DIR / f"{key}.json"
    if not path.is_file():
        known = "、".join(case_keys()) or "（无）"
        raise CaseError(f"找不到案例 {key}，可用案例：{known}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CaseError(f"{path.name} 不是合法 JSON（第 {exc.lineno} 行：{exc.msg}）") from exc

    project_raw = _require(raw.get("project"), REQUIRED_PROJECT_KEYS, where="project", path=path)
    # 材料状态不是行业：统一记为「其他」，行业差异交给 background 描述
    project_raw = {**project_raw, "project_type": ProjectType.other}
    now = utcnow()
    project = Project(id=new_id("project"), created_at=now, updated_at=now, **project_raw)

    raw_sources = raw.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise CaseError(f"{path.name} 的 sources 必须是非空数组")

    sources: list[SourceDocument] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_sources, start=1):
        source_raw = _require(item, REQUIRED_SOURCE_KEYS, where=f"sources[{index}]", path=path)
        source = SourceDocument(project_id=project.id, created_at=now, is_demo_data=True, **source_raw)
        if source.source_id.casefold() in seen:
            raise CaseError(f"{path.name} 的 source_id {source.source_id} 重复")
        seen.add(source.source_id.casefold())
        sources.append(source)

    disclaimer = str(raw.get("disclaimer") or "").strip()
    if len(disclaimer) < 10 or "演示" not in disclaimer:
        raise CaseError(f"{path.name} 的 disclaimer 必须写清「这些资料是演示用虚构内容」")
    return project, sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 IT 客户案例的三种材料状态灌入本地 SQLite")
    parser.add_argument("--db", default=None, help="库文件路径（默认取 CREATORFLOW_DB_PATH）")
    parser.add_argument("--key", default=None, help=f"只灌某一个：{'、'.join(case_keys())}")
    args = parser.parse_args(argv)

    settings = load_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    init_db(db_path)
    repo = Repository(db_path)

    keys = [args.key] if args.key else case_keys()
    if not keys:
        print(f"{CASES_DIR} 里没有案例文件")
        return 1

    print(f"库：{db_path}")
    existing = {project.name for project in repo.list_projects()}
    created = 0
    for key in keys:
        try:
            project, sources = load_case(key)
        except CaseError as exc:
            print(f"案例加载失败：{exc}")
            return 1
        if project.name in existing:
            print(f"跳过 {key}：已存在同名项目「{project.name}」")
            continue
        repo.create_project(project)
        for source in sources:
            repo.add_source(source)
        created += 1
        print(f"已灌入 {key}：{project.id}  {project.name}  资料 {len(sources)} 条（is_demo_data=1）")

    print(f"完成：新建 {created} 个项目；库内项目共 {len(repo.list_projects())} 个")
    print("提醒：这些是演示用虚构资料，对外展示与导出必须标注「演示数据」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
