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


def _content_metrics(run) -> dict:
    stats = run.stats
    return {
        "version": run.content.version,
        "claims": stats.fact_claims,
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
    attempts = len(strategy.llm.attempts) + sum(c["attempts"] for c in contents.values())

    return {
        "key": key,
        "project_id": spec.id,
        "project_type": spec.project_type.value,
        "strategy_version": strategy.strategy.version,
        "strategy_attempts": len(strategy.llm.attempts),
        "strategy_elapsed_ms": strategy.llm.elapsed_ms,
        "contents": contents,
        "export": export,
        "total_claims": total_claims,
        "supported_claims": supported,
        "source_support_rate": round(supported / total_claims, 3) if total_claims else None,
        "pending_claims": pending,
        "pending_rate": round(pending / total_claims, 3) if total_claims else None,
        "attempts": attempts,
        "wall_ms": round((time.perf_counter() - started) * 1000),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="CreatorFlow 指标自检")
    parser.add_argument("--keys", nargs="*", default=None, help="只跑指定示例")
    parser.add_argument("--out", default=None, help="JSON 输出路径")
    parser.add_argument("--db", default=str(ROOT / "build" / "eval" / "eval.db"))
    args = parser.parse_args()

    settings = load_settings()
    keys = args.keys or [item.key for item in list_examples()]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = Path(args.out) if args.out else ROOT / "build" / "eval" / f"eval_{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    repo = Repository(db_path)
    repo.init()
    llm = build_llm(settings)

    rows = [run_project(key, repo, llm, out_path.parent / "exports") for key in keys]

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
            "pending_rate": round(pending / total_claims, 3) if total_claims else None,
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
