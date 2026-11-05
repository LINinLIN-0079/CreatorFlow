"""打交付包（S1：源码 zip）。

给评审机的现实是：他们没有 uv、没有我们这台机器的环境，
所以包里必须自带"双击就能跑"的入口（start.bat），并且不依赖任何隐藏配置。

    uv run python scripts/make_package.py            # build/dist/CreatorFlow-src-<日期>.zip
    uv run python scripts/make_package.py --out x.zip

包内**绝不包含**：.env、data/*.db、logs/、.venv/、build/、.git/。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_PREFIXES = (
    ".git/",
    ".venv/",
    "build/",
    "data/",
    "exports/",
    "logs/",
    ".pytest_cache/",
    ".mypy_cache/",
    "__pycache__/",
    "_audit/",
)
EXCLUDE_SUFFIXES = (".pyc", ".db", ".db-wal", ".db-shm", ".coverage")
# 这些是"必须能跑"的文件，缺一个包就是废的
REQUIRED = ("app.py", "start.bat", "requirements.txt", "requirements-dev.txt", ".env.example", "README.md")


# Windows 的 cmd.exe 对 LF-only 的 .bat 会直接解析失败（用户双击没反应），
# PowerShell 也偏爱 CRLF，所以这两类脚本进包前一律统一成 CRLF。
CRLF_SUFFIXES = (".bat", ".cmd", ".ps1")


def to_crlf(data: bytes) -> bytes:
    """把任意换行统一成 CRLF（先归一到 LF 再加 \\r，避免 CR CR LF）。"""
    return data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def add_file(zf: zipfile.ZipFile, path: Path, arcname: str) -> None:
    """写包：文本类脚本按 CRLF 写入，其余按原字节原样打包。"""
    if path.suffix.lower() in CRLF_SUFFIXES:
        zf.writestr(
            arcname,
            to_crlf(path.read_bytes()),
            compress_type=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        )
        return
    zf.write(path, arcname)


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    )
    names = [name for name in result.stdout.decode("utf-8").split("\0") if name]
    kept = []
    for name in names:
        if any(name.startswith(prefix) for prefix in EXCLUDE_PREFIXES):
            continue
        # 显式挡 .env（哪怕有人 git add -f 过）：.env.example 除外。
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            continue
        if "__pycache__" in name or name.endswith(EXCLUDE_SUFFIXES):
            continue
        if (ROOT / name).is_file():
            kept.append(name)
    return kept


def _force_utf8_stdio() -> None:
    """输出固定用 UTF-8。

    Windows 控制台默认 GBK：本脚本的中文提示被别的程序（测试、CI）按 UTF-8 抓取时
    会在读线程里抛 UnicodeDecodeError，`capture_output` 直接变成 None。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main() -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description="打源码交付包")
    parser.add_argument("--out", default=None)
    parser.add_argument("--name", default=None, help="包内顶层目录名")
    parser.add_argument(
        "--portable",
        nargs="?",
        const="build/portable/runtime",
        default=None,
        help="打免安装包：把指定 runtime 目录一起打进去（默认 build/portable/runtime）",
    )
    args = parser.parse_args()

    missing = [name for name in REQUIRED if not (ROOT / name).is_file()]
    if missing:
        print(f"[x] 缺少必需文件：{', '.join(missing)}")
        return 1

    stamp = datetime.now().strftime("%Y%m%d")
    portable = Path(args.portable) if args.portable else None
    kind = "win64" if portable else "src"
    out = Path(args.out) if args.out else ROOT / "build" / "dist" / f"CreatorFlow-{kind}-{stamp}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    top = args.name or f"CreatorFlow-{kind}-{stamp}"

    runtime = None
    if portable is not None:
        runtime = portable if portable.is_absolute() else ROOT / portable
        # 先校验运行时，别等半个 zip 写完才发现不完整（F-24）。
        if not (runtime / "python.exe").is_file():
            print(f"[x] 运行时目录不完整：{runtime}")
            return 1

    files = tracked_files()
    written = 0
    try:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for name in files:
                add_file(zf, ROOT / name, f"{top}/{name}")
                written += 1
            # 未入库但必须随包走的文件
            for extra in ("start.bat", "scripts/pick_port.py"):
                path = ROOT / extra
                if path.is_file() and extra not in files:
                    add_file(zf, path, f"{top}/{extra}")
                    written += 1

            # 免安装包：把 Python 运行时一起塞进去（跳过缓存与 pip 自身缓存）
            if runtime is not None:
                runtime_written = 0
                for item in runtime.rglob("*"):
                    if not item.is_file():
                        continue
                    rel = item.relative_to(runtime)
                    if "__pycache__" in rel.parts or rel.parts[0] in {"Lib/_pycache_", ".cache"}:
                        continue
                    if item.suffix in {".pyc", ".pyo"}:
                        continue
                    zf.write(item, f"{top}/runtime/{rel.as_posix()}")
                    written += 1
                    runtime_written += 1
                print(f"运行时文件：{runtime_written} 个")
    except Exception:
        # 打包中途失败不留一个看起来能用的半成品（F-24）。
        out.unlink(missing_ok=True)
        raise

    size_kb = out.stat().st_size / 1024
    print(f"包：{out}")
    print(f"文件：{written} 个 · {size_kb:.1f} KB")
    print(f"顶层目录：{top}/")
    print(json.dumps({"out": str(out), "files": written, "size_kb": round(size_kb, 1)}, ensure_ascii=False))
    print("提醒：包内不含 .env / data / logs / .venv —— 用户首次运行会自己生成 data/ 与 logs/。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
