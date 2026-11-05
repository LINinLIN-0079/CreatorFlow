"""端到端冒烟（G2 判据）：三示例 × (1 策略 + 2 内容)。

用 mock 模式跑，不需要密钥、不需要联网——它证明的是"流水线本身能从头走到尾"，
不是"模型答得好"。真实模型质量由 P4 的 live 录制与人工评审覆盖。

    uv run python scripts/demo_generate.py            # 全部三示例
    uv run python scripts/demo_generate.py --key intangible_heritage
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from core.enums import ContentType  # noqa: E402
from services import content_service, strategy_service  # noqa: E402
from services.example_service import list_examples, load_into_repo  # noqa: E402
from services.llm_client import LLMClient  # noqa: E402
from storage.database import init_db  # noqa: E402
from storage.repository import Repository  # noqa: E402


def run_one(key: str, repo: Repository, llm: LLMClient) -> dict:
    spec = load_into_repo(next(item for item in list_examples() if item.key == key), repo)
    strategy = strategy_service.generate_strategy(spec.id, repo=repo, llm=llm)
    rows = {
        "key": key,
        "project_id": spec.id,
        "strategy_version": strategy.strategy.version,
        "objective": strategy.strategy.objective[:40],
        "contents": {},
    }
    for content_type in (ContentType.social_post, ContentType.short_video_script):
        run = content_service.generate_content(spec.id, content_type, repo=repo, llm=llm)
        rows["contents"][content_type.value] = {
            "version": run.content.version,
            "claims": len(run.claims),
            "pending": run.stats.pending,
            "with_source": run.stats.with_valid_source,
            "without_source": run.stats.without_source,
            "issues": [issue.code.value for issue in run.issues],
            "prompt_attempts": len(run.llm.attempts),
        }
    return rows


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
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", action="append", help="只跑指定示例（可重复）")
    parser.add_argument("--db", default=str(ROOT / "build" / "g2_demo.db"))
    parser.add_argument("--force", action="store_true", help="目标库已存在时直接重建")
    args = parser.parse_args()

    settings = load_settings()
    db_path = Path(args.db)
    if not _guard_existing_db(db_path, force=args.force):
        return 1
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    init_db(db_path)

    repo = Repository(db_path)
    llm = LLMClient(settings)
    keys = args.key or [item.key for item in list_examples()]

    summaries = [run_one(key, repo, llm) for key in keys]
    (ROOT / "build" / "g2_summary.json").write_text(
        json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"数据库：{db_path}")
    print(f"模式：{settings.effective_mode}（{settings.mode_reason or '已配置密钥'}）")
    for item in summaries:
        contents = item["contents"]
        social = contents[ContentType.social_post.value]
        video = contents[ContentType.short_video_script.value]
        print(
            f"- {item['key']:<20} 策略v{item['strategy_version']}  "
            f"文案v{social['version']}({social['claims']} 主张/{social['pending']} 待核实)  "
            f"脚本v{video['version']}({video['claims']} 主张/{video['pending']} 待核实)"
            f"  issues={sorted(set(social['issues']) | set(video['issues']))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
