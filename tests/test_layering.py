"""分层约束的可执行版本（`docs/plan/01-technical-design.md` §4）。

依赖只能单向：`ui → services → core / storage`。
用 AST 扫描 import 语句而不是靠人记——违规时直接指出 文件:行号 与违规模块。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# 目录 → 禁止 import 的模块前缀
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "core": ("streamlit", "httpx", "sqlite3", "storage"),
    "services": ("streamlit",),
    "ui": ("httpx", "sqlite3", "services.llm_client", "core.validation"),
    "storage": ("streamlit", "httpx", "services"),
}


def _iter_modules(directory: str):
    base = ROOT / directory
    for path in sorted(base.rglob("*.py")):
        yield path


def _imported_names(tree: ast.AST) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hits += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            hits.append((node.lineno, node.module))
    return hits


@pytest.mark.parametrize("directory", sorted(FORBIDDEN))
def test_分层依赖方向(directory: str) -> None:
    banned = FORBIDDEN[directory]
    violations: list[str] = []
    for path in _iter_modules(directory):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, module in _imported_names(tree):
            for prefix in banned:
                if module == prefix or module.startswith(prefix + "."):
                    violations.append(f"{path.relative_to(ROOT)}:{lineno} -> {module}")
    assert not violations, "存在违反分层约束的 import：\n" + "\n".join(violations)


def test_分层目录都存在() -> None:
    for directory in FORBIDDEN:
        assert (ROOT / directory).is_dir(), f"缺少目录 {directory}/"
