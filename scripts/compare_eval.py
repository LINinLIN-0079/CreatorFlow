"""把多次 eval_run.py 的 JSON 并成一张对账表（本地模型 vs 云端 vs mock 基线）。

用法：
    python scripts/compare_eval.py --run 本地:build/eval/eval_it_x.json --run 云端:build/eval/eval_it_y.json --out 对账表.md

每个 --run 是 "标签:JSON 路径"。脚本只读 JSON，不重新调模型。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_run(spec: str) -> tuple[str, dict]:
    label, _, path = spec.partition(":")
    if not path:
        raise SystemExit(f"--run 需要写成 标签:路径，收到 {spec}")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return label or Path(path).stem, data


def content_row(run: dict, key: str, content_type: str) -> dict | None:
    for row in run["projects"]:
        if row["key"] == key:
            return row["contents"].get(content_type)
    return None


def build_table(runs: list[tuple[str, dict]]) -> str:
    labels = [label for label, _ in runs]
    keys = [row["key"] for row in runs[0][1]["projects"]]
    types = ["short_video_script", "social_post"]

    out: list[str] = []
    out.append("| 案例 | 内容类型 | " + " | ".join(labels) + " |")
    out.append("|---|---|" + "|".join(["---"] * len(labels)) + "|")

    for key in keys:
        for content_type in types:
            cells = []
            for _, run in runs:
                m = content_row(run, key, content_type)
                if not m:
                    cells.append("—")
                    continue
                cells.append(
                    f'{m["body_chars"]} 字 / {m["claims"]} 主张 / 挂来源 {m["with_valid_source"]} / 试 {m["attempts"]} 次 / {m["elapsed_ms"]}ms'
                )
            out.append(f"| {key} | {content_type} | " + " | ".join(cells) + " |")

    out.append("")
    out.append("| 汇总 | " + " | ".join(labels) + " |")
    out.append("|---|" + "|".join(["---"] * len(labels)) + "|")
    fields = [
        ("主张总数", "total_claims"),
        ("挂上来源的主张", "supported_claims"),
        ("来源支持率", "source_support_rate"),
        ("待核实主张", "pending_claims"),
        ("模型尝试次数", "attempts"),
        ("总耗时(ms)", "wall_ms"),
    ]
    for title, field in fields:
        cells = []
        for _, run in runs:
            value = run["aggregate"].get(field)
            if field == "source_support_rate":
                value = "—" if value is None else f"{value * 100:.1f}%"
            cells.append(str(value))
        out.append(f"| {title} | " + " | ".join(cells) + " |")

    out.append("")
    out.append("| 导出 | " + " | ".join(labels) + " |")
    out.append("|---|" + "|".join(["---"] * len(labels)) + "|")
    for key in keys:
        cells = []
        for _, run in runs:
            exp = next((r["export"] for r in run["projects"] if r["key"] == key), {})
            if "error" in exp:
                cells.append(f'导出失败：{exp["error"][:40]}')
            else:
                cells.append(f'{exp.get("total_claims", "—")} 条主张 / {exp.get("chars", "—")} 字符')
        out.append(f"| {key} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="多次 eval 结果并成对账表")
    parser.add_argument("--run", action="append", required=True, help='标签:JSON 路径，可多次给')
    parser.add_argument("--out", default=None, help="输出 markdown 路径")
    args = parser.parse_args()

    runs = [load_run(spec) for spec in args.run]
    table = build_table(runs)
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(table + "\n", encoding="utf-8")
        print(f"written {path}")
    else:
        print(table)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
