"""指标自检（G4 判据的一部分）：三示例跑通后，把可量化的东西量出来。

只测三个指标，多了没人看：

1. **来源支持率** = 有真实来源支撑的事实性主张 / 全部事实性主张
2. **待核实主张数** = 生成后仍需人工确认的条数（越少说明素材越充分，不是越好）
3. **生成耗时与尝试次数** = 端到端耗时 + 每个阶段实际请求了几次

刻意**不**测「阅读量提升」「转化率」——没有任何真实投放数据，测了就是编。

    uv run python scripts/eval_run.py
    uv run python scripts/eval_run.py --keys local_tourism --out build/eval/one.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from core.enums import ContentType  # noqa: E402
from services import content_service, strategy_service  # noqa: E402
from services.example_service import list_examples, load_into_repo  # noqa: E402
from services.llm_factory import build_llm  # noqa: E402
from storage.repository import Repository  # noqa: E402


class _Loaded:
    """库里已存在项目的轻量句柄：只要 id，其余信息从库读。"""

    def __init__(self, project_id: str) -> None:
        self.id = project_id


def _content_metrics(run) -> dict:
    stats = run.stats
    return {
        "version": run.content.version,
        "claims": stats.fact_claims,
        "all_claims": len(run.claims),
        "with_valid_source": stats.with_valid_source,
        "without_source": stats.without_source,
        "pending": stats.pending,
        "duplicates_merged": stats.duplicates_merged,
        "issues": len(run.issues),
        "attempts": len(run.llm.attempts),
        "elapsed_ms": run.llm.elapsed_ms,
        "body_chars": len(run.content.body),
    }


def run_project(key: str, repo: Repository, llm, out_dir: Path) -> dict:
    spec = load_into_repo(next(item for item in list_examples() if item.key == key), repo)
    return run_loaded(key, spec.id, repo, llm, out_dir, project_type=spec.project_type.value)


def run_loaded(key: str, project_id: str, repo: Repository, llm, out_dir: Path, *, project_type: str) -> dict:
    """对库里已存在的项目跑一遍（IT 案例走这里：样例先灌库，再按库内 id 评）。"""
    spec = _Loaded(project_id)
    started = time.perf_counter()

    strategy = strategy_service.generate_strategy(spec.id, repo=repo, llm=llm)
    contents = {}
    for content_type in (ContentType.short_video_script, ContentType.social_post):
        run = content_service.generate_content(spec.id, content_type, repo=repo, llm=llm)
        contents[content_type.value] = _content_metrics(run)

    export = None
    try:
        from services import export_service

        result = export_service.export_markdown(spec.id, repo=repo, export_dir=out_dir)
        export = {
            "file": result.filename,
            "pending": result.doc.pending_count,
            "total_claims": result.doc.total_claim_count,
            "chars": len(result.doc.markdown),
        }
    except Exception as exc:  # 导出失败不应让指标脚本整体失败
        export = {"error": f"{type(exc).__name__}: {exc}"}

    total_claims = sum(c["claims"] for c in contents.values())
    supported = sum(c["with_valid_source"] for c in contents.values())
    pending = sum(c["pending"] for c in contents.values())
    # pending 含事实/推断/缺资料三类，分母必须用全部主张，否则比例会超过 100%。
    reviewable = sum(c["all_claims"] for c in contents.values())
    attempts = len(strategy.llm.attempts) + sum(c["attempts"] for c in contents.values())

    return {
        "key": key,
        "project_id": spec.id,
        "project_type": project_type,
        "strategy_version": strategy.strategy.version,
        "strategy_attempts": len(strategy.llm.attempts),
        "strategy_elapsed_ms": strategy.llm.elapsed_ms,
        "contents": contents,
        "export": export,
        "total_claims": total_claims,
        "supported_claims": supported,
        "source_support_rate": round(supported / total_claims, 3) if total_claims else None,
        "pending_claims": pending,
        "pending_rate": round(pending / reviewable, 3) if reviewable else None,
        "attempts": attempts,
        "wall_ms": round((time.perf_counter() - started) * 1000),
    }


def _guard_existing_db(db_path: Path, *, force: bool) -> bool:
    """目标库已存在时先确认（审计 F-23）：整库重建不可恢复，误传 --db 会删掉真实数据。"""
    if not db_path.exists() or force:
        return True
    if not sys.stdin.isatty():
        print(f"{db_path} 已存在。为避免误删，非交互环境请加 --force。")
        return False
    try:
        answer = input(f"{db_path} 已存在，会整库重建（原数据不可恢复）。继续？[y/N] ")
    except EOFError:  # 非交互环境（管道、NUL 设备）拿不到回答，按拒绝处理
        print(f"{db_path} 已存在。为避免误删，非交互环境请加 --force。")
        return False
    return answer.strip().lower() in {"y", "yes"}


def main() -> int:
    parser = argparse.ArgumentParser(description="CreatorFlow 指标自检")
    parser.add_argument("--keys", nargs="*", default=None, help="只跑指定示例")
    parser.add_argument("--out", default=None, help="JSON 输出路径")
    parser.add_argument("--db", default=str(ROOT / "build" / "eval" / "eval.db"))
    parser.add_argument("--force", action="store_true", help="目标库已存在时直接重建")
    parser.add_argument(
        "--it-cases",
        action="store_true",
        help="改评 IT 客户案例（examples/it_cases/*.json，三种材料状态）",
    )
    args = parser.parse_args()

    settings = load_settings()
    keys = args.keys or [item.key for item in list_examples()]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    default_name = "eval_it_" if args.it_cases else "eval_"
    out_path = Path(args.out) if args.out else ROOT / "build" / "eval" / f"{default_name}{stamp}.json"
    db_path = Path(args.db)
    if not _guard_existing_db(db_path, force=args.force):
        return 1
    out_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    repo = Repository(db_path)
    repo.init()
    llm = build_llm(settings)
    exports_dir = out_path.parent / "exports"

    if args.it_cases:
        import seed_it_cases  # 同目录脚本，随 eval_run 一起运行

        case_keys = args.keys or seed_it_cases.case_keys()
        rows = []
        for key in case_keys:
            project, sources = seed_it_cases.load_case(key)
            repo.create_project(project)
            for source in sources:
                repo.add_source(source)
            rows.append(
                run_loaded(
                    key,
                    project.id,
                    repo,
                    llm,
                    exports_dir,
                    project_type=project.project_type.value,
                )
            )
    else:
        rows = [run_project(key, repo, llm, exports_dir) for key in keys]

    total_claims = sum(row["total_claims"] for row in rows)
    supported = sum(row["supported_claims"] for row in rows)
    pending = sum(row["pending_claims"] for row in rows)
    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "llm_mode": settings.effective_mode,
        "model": settings.model,
        "projects": rows,
        "aggregate": {
            "projects": len(rows),
            "total_claims": total_claims,
            "supported_claims": supported,
            "source_support_rate": round(supported / total_claims, 3) if total_claims else None,
            "pending_claims": pending,
            "pending_rate": round(pending / reviewable, 3) if reviewable else None,
            "attempts": sum(row["attempts"] for row in rows),
            "wall_ms": sum(row["wall_ms"] for row in rows),
        },
    }
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"模式：{settings.effective_mode}  模型：{settings.model}")
    print(f"{'示例':<22}{'主张':>5}{'有来源':>7}{'支持率':>8}{'待核实':>7}{'尝试':>5}{'耗时ms':>8}")
    for row in rows:
        rate = "-" if row["source_support_rate"] is None else f"{row['source_support_rate']:.1%}"
        print(
            f"{row['key']:<22}{row['total_claims']:>5}{row['supported_claims']:>7}"
            f"{rate:>8}{row['pending_claims']:>7}{row['attempts']:>5}{row['wall_ms']:>8}"
        )
    agg = summary["aggregate"]
    rate = "-" if agg["source_support_rate"] is None else f"{agg['source_support_rate']:.1%}"
    print(f"{'合计':<22}{agg['total_claims']:>5}{agg['supported_claims']:>7}{rate:>8}"
          f"{agg['pending_claims']:>7}{agg['attempts']:>5}{agg['wall_ms']:>8}")
    print(f"JSON：{out_path}")
    print("说明：待核实数不是缺陷指标——它反映「资料够不够支撑主张」，导出时会随文件带出去。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
