"""本地模型自检：在把界面指过去之前，先用数字说清「这台机器能不能跑、跑多快」。

只查四件事，多了一件都不加（多了没人看）：

1. **服务是否可达**：`{base_url}/models`（OpenAI 兼容形状）。Ollama 额外读 `/api/tags` 看装了哪些模型。
2. **JSON 是否服从**：整条链路靠 `response_format={"type":"json_object"}`。
   小模型最容易在这里翻车——不测试就接界面，等于把故障留给现场。
3. **上下文够不够**：本项目一次要喂 ~6–10k tokens；Ollama 默认 4k，不显式抬高就会截断。
4. **有多快**：整篇耗时 + 生成速度（tok/s），这是"能不能现场演示"的唯一硬指标。

用法：

    python scripts/check_local.py                        # 用环境变量里的配置
    python scripts/check_local.py --base-url http://127.0.0.1:11434/v1 --model qwen3:8b
    python scripts/check_local.py --json build/eval/local_check.json

只依赖标准库：模型还没装时也要能跑起来，所以不用 httpx。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "build" / "eval" / "local_check.json"

# 三个 JSON 任务：从"几乎必过"到"接近真实 prompt"，用来量服从率而不是碰运气。
JSON_TASKS: tuple[tuple[str, str, int], ...] = (
    (
        "最小结构",
        '只输出 JSON，不要任何解释。字段：{"ok": true, "note": "字符串"}',
        64,
    ),
    (
        "数组与枚举",
        "只输出 JSON。给出一条传播策略，字段："
        '{"pillars":[{"name":"字符串","angle":"字符串"}],"scenario":"intangible_heritage|local_tourism|cultural_product|other"}',
        256,
    ),
    (
        "接近真实（主张+来源编号）",
        "只输出 JSON，不要 Markdown 代码块。你是传播内容审核助手。根据资料 S1、S2 生成一条 80 字以内的社交文案，"
        "并把其中的事实性主张拆出来。字段："
        '{"body":"文案","claims":[{"text":"主张原文","source_id":"S1|S2","kind":"factual|inference|missing_info"}]}'
        "。资料：S1「试点门店 3 家，缺货率由 6.1% 降至 3.4%」；S2「交付周期 14 周，上线培训覆盖 42 名店员」。",
        512,
    ),
)


def _post(url: str, payload: dict, api_key: str, timeout: float) -> tuple[int, dict, float]:
    """返回 (状态码, 解析后的响应, 耗时秒)。4xx/5xx 也照常返回体，方便看原因。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            elapsed = time.perf_counter() - started
            try:
                return response.status, json.loads(body), elapsed
            except json.JSONDecodeError:
                return response.status, {"_raw": body[:400]}, elapsed
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        elapsed = time.perf_counter() - started
        try:
            return exc.code, json.loads(body), elapsed
        except json.JSONDecodeError:
            return exc.code, {"_raw": body[:400]}, elapsed
    except Exception as exc:  # noqa: BLE001 - 网络错误一律当成"不可用"回填
        return 0, {"_error": f"{type(exc).__name__}: {exc}"}, time.perf_counter() - started


def _get(url: str, api_key: str, timeout: float) -> tuple[int, object]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception:  # noqa: BLE001
        return 0, None


def check_service(base_url: str, model: str, api_key: str, timeout: float) -> dict:
    base = base_url.rstrip("/")
    status, payload = _get(f"{base}/models", api_key, timeout)
    ids: list[str] = []
    if isinstance(payload, dict):
        ids = [str(item.get("id", "")) for item in payload.get("data", []) if isinstance(item, dict)]
    # Ollama 的 /api/tags 在 base 去掉 /v1 之后
    tags: list[str] = []
    root = base[:-3] if base.endswith("/v1") else base
    tag_status, tag_payload = _get(f"{root}/api/tags", api_key, timeout)
    if isinstance(tag_payload, dict):
        tags = [str(item.get("name", "")) for item in tag_payload.get("models", []) if isinstance(item, dict)]
    present = model in ids or model in tags or any(name.split(":")[0] == model.split(":")[0] for name in tags)
    return {
        "base_url": base,
        "models_status": status,
        "models": ids[:20],
        "ollama_tags": tags[:20],
        "model": model,
        "model_present": present,
    }


NO_THINK = False  # --no-think：给思考型模型（Qwen3 等）前置 /no_think


def _maybe_no_think(prompt: str) -> str:
    return f"/no_think {prompt}" if NO_THINK else prompt


def run_json_task(task: tuple[str, str, int], base_url: str, model: str, api_key: str, timeout: float) -> dict:
    label, prompt, max_tokens = task
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": _maybe_no_think(prompt)}],
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    status, body, elapsed = _post(f"{base_url.rstrip('/')}/chat/completions", payload, api_key, timeout)
    text = ""
    usage = {}
    if isinstance(body, dict):
        choices = body.get("choices") or []
        if choices:
            text = str((choices[0].get("message") or {}).get("content") or "")
        usage = body.get("usage") or {}
    ok = False
    parsed_ok = False
    if text.strip():
        try:
            json.loads(text)
            parsed_ok = True
        except json.JSONDecodeError:
            # 常见退化形态：```json 包裹
            stripped = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            try:
                json.loads(stripped)
                parsed_ok = True
            except json.JSONDecodeError:
                parsed_ok = False
    ok = status == 200 and parsed_ok
    completion_tokens = int(usage.get("completion_tokens") or 0)
    speed = round(completion_tokens / elapsed, 1) if elapsed > 0 and completion_tokens else None
    return {
        "task": label,
        "http_status": status,
        "json_ok": ok,
        "elapsed_s": round(elapsed, 2),
        "completion_tokens": completion_tokens,
        "tok_per_s": speed,
        "preview": text[:120].replace("\n", " "),
        "error": "" if status == 200 else str(body)[:200],
    }


def probe_context(base_url: str, model: str, api_key: str, timeout: float, target: int = 8000) -> dict:
    """灌一段长输入，看服务是报超长错误还是正常回包。

    判定只用了两个证据：HTTP 200 且回包非空 → 这个长度可用；否则不可用。
    不用 tokenizer 精确计数——目的是"够不够"，不是"到底多少"。
    """
    filler = "资料：试点门店 3 家，缺货率由 6.1% 降至 3.4%，交付周期 14 周。" * max(1, target // 40)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": _maybe_no_think(filler + "\n只回一个字：好")}],
        "max_tokens": 16,
    }
    status, body, elapsed = _post(f"{base_url.rstrip('/')}/chat/completions", payload, api_key, timeout)
    text = ""
    if isinstance(body, dict) and body.get("choices"):
        text = str((body["choices"][0].get("message") or {}).get("content") or "")
    return {
        "approx_chars": len(filler),
        "http_status": status,
        "usable": status == 200 and bool(text.strip()),
        "elapsed_s": round(elapsed, 2),
        "error": "" if status == 200 else str(body)[:200],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地模型自检（可达 / JSON 服从 / 上下文 / 速度）")
    parser.add_argument("--base-url", default=os.environ.get("CREATORFLOW_LLM_BASE_URL", "http://127.0.0.1:11434/v1"))
    parser.add_argument("--model", default=os.environ.get("CREATORFLOW_LLM_MODEL", "qwen3:8b"))
    parser.add_argument("--api-key", default=os.environ.get("CREATORFLOW_LLM_API_KEY", "ollama"))
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--json", default=str(DEFAULT_OUT), help="结果落盘路径（留空则不写文件）")
    parser.add_argument(
        "--no-think",
        action="store_true",
        help="给每条 prompt 前置 /no_think：思考型模型（Qwen3 等）开思考时 content 会是空串，必须加",
    )
    args = parser.parse_args(argv)
    global NO_THINK
    NO_THINK = bool(args.no_think)

    started = time.perf_counter()
    service = check_service(args.base_url, args.model, args.api_key, min(args.timeout, 30))
    if service["models_status"] != 200 and not service["ollama_tags"]:
        print(f"✗ 连不上 {service['base_url']}：/models 返回 {service['models_status']}，/api/tags 也没有模型列表。")
        print("  本地还没跑起来？先启动 Ollama（或等价服务），再用同样的参数重跑本脚本。")
        return 2

    print(f"服务：{service['base_url']}")
    print(f"模型：{args.model}  {'已安装' if service['model_present'] else '⚠ 未在列表里（可能名字不对）'}")
    if service["ollama_tags"]:
        print(f"Ollama 已装模型：{'、'.join(service['ollama_tags'][:10])}")

    tasks = [run_json_task(task, args.base_url, args.model, args.api_key, args.timeout) for task in JSON_TASKS]
    context = probe_context(args.base_url, args.model, args.api_key, args.timeout)
    passed = sum(1 for item in tasks if item["json_ok"])
    speeds = [item["tok_per_s"] for item in tasks if item["tok_per_s"]]

    print("\nJSON 服从性（response_format=json_object）")
    for item in tasks:
        mark = "✓" if item["json_ok"] else "✗"
        speed = f"{item['tok_per_s']} tok/s" if item["tok_per_s"] else "—"
        print(f"  {mark} {item['task']:<16} HTTP {item['http_status']}  {item['elapsed_s']:>6.2f}s  {speed}")
        if not item["json_ok"]:
            print(f"      {item['preview'] or item['error']}")
    print(f"  → {passed}/{len(tasks)} 通过")

    print("\n上下文探测（约 8k 字符）")
    print(f"  {'✓ 可用' if context['usable'] else '✗ 不可用'}  HTTP {context['http_status']}  {context['elapsed_s']}s")
    if not context["usable"]:
        print(f"      {context['error']}")
        print("      提示：Ollama 默认上下文 4096，需要 OLLAMA_CONTEXT_LENGTH=16384 或 num_ctx 参数。")

    print("\n速度")
    if speeds:
        print(f"  生成速度：中位 {statistics.median(speeds)} tok/s（最快 {max(speeds)}，最慢 {min(speeds)}）")
    else:
        print("  生成速度：测不出来（三个任务都没成功）")

    verdict = passed == len(tasks) and context["usable"]
    print(f"\n结论：{'可以接到界面' if verdict else '先别接界面——上面标 ✗ 的项要先解决'}")
    print(f"总耗时 {time.perf_counter() - started:.1f}s")

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(
                {
                    "service": service,
                    "json_tasks": tasks,
                    "context": context,
                    "verdict": verdict,
                    "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"结果已写入 {out}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
