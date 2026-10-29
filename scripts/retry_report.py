"""重试前后的成功率对比（可复跑）。

这不是"真实 API 的成功率"，而是**用确定的故障模型驱动真实重试代码**得到的对比：
同一个故障模型下，只改一个变量——自动修复重试开不开。

故障模型（模拟"模型经常写不对"的现状，参数可调）：
  - 首次尝试：35% 概率输出"格式不对"（字段错），25% 概率输出"内容太单薄"（校验不过），40% 通过；
  - 进入过修复轮（请求体里带了失败原因）：错误率随之下降（第一次修复 25%，第二次修复 12%）——
    因为真实世界里把具体原因喂回去，模型确实更容易改对；这一步是**假设**，不是实测。

用法：
    uv run python scripts/retry_report.py            # 默认 300 轮
    uv run python scripts/retry_report.py --episodes 1000
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from config.settings import load_settings  # noqa: E402
from core.enums import ProjectType  # noqa: E402
from core.llm_io import StrategyOut  # noqa: E402
from services import llm_client, mock_llm  # noqa: E402
from services.llm_client import LLMClient, LlmError  # noqa: E402
from tests.factories import make_project, make_source  # noqa: E402

PROJECT = make_project(project_type=ProjectType.intangible_heritage)
SOURCES = [make_source(PROJECT.id, source_id=f"S{n}") for n in (1, 2, 3)]

# 各轮失败概率：首轮 60%，第一次修复后 25%，第二次修复后 12%
FAIL_RATE_BY_REPAIR_ROUND = (0.60, 0.25, 0.12)
SCHEMA_SHARE = 0.6  # 失败里"格式不对"的比例，其余算"内容太单薄"


def _thin_strategy_json(rng: random.Random) -> str:
    """内容单薄但字段合法的输出（走 check 回调那条修复路径）。"""
    data = mock_llm.strategy_out(PROJECT, SOURCES).model_dump()
    data["key_messages"] = [data["key_messages"][0]]
    data["content_pillars"] = []
    return json.dumps(data, ensure_ascii=False)


def _broken_schema_json() -> str:
    """字段名自造（真实案例里模型就是这么写的）。"""
    return json.dumps(
        {"objective": "把包里能装什么讲清楚", "claim": "尺寸 38x34x10cm", "source_ids": ["S1"]},
        ensure_ascii=False,
    )


def _run_once(settings, rng: random.Random) -> tuple[bool, int]:
    """跑一次生成，返回 (是否成功, 用了几次请求)。"""
    state = {"round": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        repaired = "未通过校验" in body
        round_index = 1 if repaired else 0
        state["round"] = max(state["round"], round_index)
        fail_rate = FAIL_RATE_BY_REPAIR_ROUND[min(round_index, len(FAIL_RATE_BY_REPAIR_ROUND) - 1)]
        if rng.random() < fail_rate:
            payload = _broken_schema_json() if rng.random() < SCHEMA_SHARE else _thin_strategy_json(rng)
        else:
            payload = mock_llm.strategy_out(PROJECT, SOURCES).model_dump_json()
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": payload}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
        )

    client = LLMClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
        rng=random.Random(11),
    )
    try:
        client.generate_json(
            "strategy",
            out_model=StrategyOut,
            project=PROJECT,
            sources=SOURCES,
            idempotency_key="retry-report",
        )
    except LlmError:
        return False, state["round"] + 1
    return True, state["round"] + 1


def _measure(settings, episodes: int, seed: int) -> dict[str, float | int]:
    rng = random.Random(seed)
    ok = 0
    calls = 0
    for _ in range(episodes):
        success, used = _run_once(settings, rng)
        ok += int(success)
        calls += used
    return {
        "episodes": episodes,
        "ok": ok,
        "success_rate": round(ok / episodes * 100, 1),
        "avg_calls": round(calls / episodes, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episodes", type=int, default=300)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    base = dataclasses.replace(load_settings(dotenv=""), llm_mode="live", api_key="sk-report-0000000000")

    original_repair = llm_client.MAX_REPAIR_ATTEMPTS
    try:
        # 重试前：把自动修复关掉（只跑一次），这就是用户之前看到的"一次不成就算失败"
        llm_client.MAX_REPAIR_ATTEMPTS = 0
        before = _measure(base, args.episodes, args.seed)
    finally:
        llm_client.MAX_REPAIR_ATTEMPTS = original_repair

    after = _measure(base, args.episodes, args.seed)

    report = {
        "fault_model": {
            "fail_rate_by_repair_round": FAIL_RATE_BY_REPAIR_ROUND,
            "schema_share": SCHEMA_SHARE,
            "note": "故障模型是假设值，不是真实 API 的错误率；对比里唯一变化的变量是有没有自动修复重试",
        },
        "before_repair_disabled": before,
        "after_repair_max2": after,
        "delta_pp": round(float(after["success_rate"]) - float(before["success_rate"]), 1),
    }
    out_dir = ROOT / "build" / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "retry_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\n写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
