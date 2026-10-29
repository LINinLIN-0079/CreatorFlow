"""示例资料装载：把 `examples/*.json` 变成与真实输入**结构完全相同**的项目与资料。

三个示例共用这一个装载器，因此"三场景共用一套引擎"不是口号：
后面 P2 的工作流拿到的入参，和用户自己填表得到的入参是同一个形状。

一条硬规则在这里落地：示例资料的 `is_demo_data` 恒为 `True`，
不读取 JSON 里的值——因为示例文件的真实性不该由示例文件自己声明。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import ROOT
from core.enums import ProjectType
from core.ids import new_id, utcnow
from core.schemas import Project, SourceDocument

EXAMPLES_DIR: Path = ROOT / "examples"
REQUIRED_TOP_KEYS = frozenset({"key", "display_name", "disclaimer", "project", "sources"})
REQUIRED_PROJECT_KEYS = frozenset(
    {
        "name",
        "project_type",
        "background",
        "goals",
        "audiences",
        "platforms",
        "tone",
        "content_constraints",
    }
)
REQUIRED_SOURCE_KEYS = frozenset({"source_id", "source_type", "title", "content"})


class ExampleError(RuntimeError):
    """示例文件缺失或不合规；消息本身可直接展示给使用者。"""


@dataclass(frozen=True, slots=True)
class ExampleSpec:
    """一个示例场景：元信息 + 可直接进入工作流的项目与资料。"""

    key: str
    display_name: str
    disclaimer: str
    project: Project
    sources: tuple[SourceDocument, ...] = field(default_factory=tuple)

    @property
    def project_type(self) -> ProjectType:
        return self.project.project_type

    def pipeline_input(self) -> dict[str, object]:
        """工作流入参。三个示例走的是同一套键，测试会断言这一点。"""
        return {
            "project": self.project,
            "sources": list(self.sources),
            "known_source_ids": {s.source_id for s in self.sources},
        }


def example_paths() -> list[Path]:
    if not EXAMPLES_DIR.is_dir():
        return []
    return sorted(EXAMPLES_DIR.glob("*.json"))


def example_keys() -> list[str]:
    return [path.stem for path in example_paths()]


def _fail(path: Path, message: str) -> ExampleError:
    return ExampleError(f"示例文件 {path.name} 不合规：{message}")


def _require(mapping: object, keys: frozenset[str], *, path: Path, where: str) -> dict:
    if not isinstance(mapping, dict):
        raise _fail(path, f"{where} 必须是对象")
    missing = sorted(keys - mapping.keys())
    if missing:
        raise _fail(path, f"{where} 缺少字段 {'、'.join(missing)}")
    unknown = sorted(mapping.keys() - keys)
    if unknown:
        raise _fail(path, f"{where} 有未知字段 {'、'.join(unknown)}（拼错字段名会被这里拦住）")
    return mapping


def load_example(key: str) -> ExampleSpec:
    """按 key 加载；任何不合规都抛 `ExampleError`，绝不"尽力而为"地猜。"""
    path = EXAMPLES_DIR / f"{key}.json"
    if not path.is_file():
        known = "、".join(example_keys()) or "（无）"
        raise ExampleError(f"找不到示例 {key}，可用示例：{known}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _fail(path, f"不是合法 JSON（第 {exc.lineno} 行：{exc.msg}）") from exc

    top = _require(raw, REQUIRED_TOP_KEYS, path=path, where="根对象")
    if top["key"] != key:
        raise _fail(path, f"key 字段是 {top['key']}，与文件名 {key} 不一致")

    project_raw = _require(top["project"], REQUIRED_PROJECT_KEYS, path=path, where="project")
    if project_raw["project_type"] != key:
        raise _fail(path, f"project_type 是 {project_raw['project_type']}，与示例 key {key} 不一致")

    now = utcnow()
    project = Project(
        id=new_id("project"),
        created_at=now,
        updated_at=now,
        **project_raw,
    )

    if not isinstance(top["sources"], list) or not top["sources"]:
        raise _fail(path, "sources 必须是非空数组")

    sources: list[SourceDocument] = []
    seen: set[str] = set()
    for index, item in enumerate(top["sources"], start=1):
        source_raw = _require(item, REQUIRED_SOURCE_KEYS, path=path, where=f"sources[{index}]")
        source = SourceDocument(
            project_id=project.id,
            created_at=now,
            is_demo_data=True,  # 不读文件里的值：示例资料永远是演示数据
            **source_raw,
        )
        folded = source.source_id.casefold()
        if folded in seen:
            raise _fail(path, f"source_id {source.source_id} 重复")
        seen.add(folded)
        sources.append(source)

    disclaimer = top["disclaimer"]
    if not isinstance(disclaimer, str) or len(disclaimer.strip()) < 10:
        raise _fail(path, "disclaimer 必须写清「这些资料是演示用虚构内容」")

    return ExampleSpec(
        key=key,
        display_name=str(top["display_name"]),
        disclaimer=disclaimer.strip(),
        project=project,
        sources=tuple(sources),
    )


def list_examples() -> list[ExampleSpec]:
    return [load_example(key) for key in example_keys()]


def load_into_repo(spec: ExampleSpec, repo) -> Project:  # noqa: ANN001 - 避免 services 直接依赖 storage
    """把一个示例写进库（项目 + 资料），返回落库后的 Project。"""
    project = repo.create_project(spec.project)
    for source in spec.sources:
        repo.add_source(source)
    return project
