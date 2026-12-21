"""偏好设置：唯一读写 `data/settings.json` 的地方。

为什么单独一层，而不是散在页面里：
- 偏好要能在**服务层**生效（提取上限、引文严格度、图谱分簇、导出默认格式），
  UI 只负责收集，不该让 service import streamlit；
- 文件可能被手改坏，读的时候必须逐字段兜底——一个字段写错不该把整套设置清空；
- 密钥**永远不进这个文件**。这一条写在这里，比写在文档里更难违反。

路径：与数据库同目录（默认 `data/settings.json`），随项目数据一起被 `.gitignore` 忽略。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

from config.logging_conf import get_logger
from core.enums import EXPORT_LABEL, ExportFormat

log = get_logger(__name__)

FILE_NAME = "settings.json"

MAX_ENTITIES_CHOICES: tuple[int, ...] = (10, 20, 30, 40)
LABEL_MODES: tuple[str, ...] = ("name", "name_type")
CLUSTER_MODES: tuple[str, ...] = ("type", "message")
DEFAULT_FORMATS: tuple[ExportFormat, ...] = (
    ExportFormat.markdown,
    ExportFormat.json,
    ExportFormat.mermaid,
)


@dataclass(frozen=True)
class Preferences:
    """全部偏好。默认值就是"我们推荐的用法"，不改也能用。"""

    # ① 提取
    max_entities: int = 30
    strict_quotes: bool = True
    low_confidence: float = 0.35
    auto_advance: bool = True
    auto_approve_relations: bool = False

    # ② 图谱
    node_label_mode: str = "name"
    graph_cluster: str = "type"
    show_edge_labels: bool = True
    graph_name: str = "信息图谱"

    # ③ 导出
    default_formats: tuple[str, ...] = tuple(item.value for item in DEFAULT_FORMATS)
    include_full_sources: bool = False
    redact_export: bool = True
    redact_terms: str = ""

    # ④ 隐私
    local_only: bool = False

    def normalized(self) -> Preferences:
        """把所有字段收进合法范围；不合法的回默认，不抛异常。"""
        notes: list[str] = []
        max_entities = self.max_entities if self.max_entities in MAX_ENTITIES_CHOICES else 30
        if max_entities != self.max_entities:
            notes.append(f"max_entities={self.max_entities!r} 不在允许范围，已回到 30")

        low = self.low_confidence
        if not isinstance(low, (int, float)) or not 0.0 <= float(low) <= 0.9:
            notes.append(f"low_confidence={low!r} 不合法，已回到 0.35")
            low = 0.35

        label = self.node_label_mode if self.node_label_mode in LABEL_MODES else "name"
        if label != self.node_label_mode:
            notes.append(f"node_label_mode={self.node_label_mode!r} 不合法，已回到 name")

        cluster = self.graph_cluster if self.graph_cluster in CLUSTER_MODES else "type"
        if cluster != self.graph_cluster:
            notes.append(f"graph_cluster={self.graph_cluster!r} 不合法，已回到 type")

        name = self.graph_name.strip() if isinstance(self.graph_name, str) else ""
        if len(name) > 30:
            name = name[:30]
        if not name:
            notes.append(f"graph_name={self.graph_name!r} 为空，已回到「信息图谱」")
            name = Preferences.graph_name

        formats = [item for item in self.default_formats if item in {f.value for f in ExportFormat}]
        if not formats:
            formats = [item.value for item in DEFAULT_FORMATS]
            notes.append("default_formats 为空或不合法，已回到 md/json/mermaid")

        for note in notes:
            log.warning("preferences normalized: %s", note)

        return replace(
            self,
            max_entities=int(max_entities),
            low_confidence=float(low),
            node_label_mode=label,
            graph_cluster=cluster,
            graph_name=name,
            default_formats=tuple(dict.fromkeys(formats)),
        )

    # ── 派生 ────────────────────────────────────────────────
    @property
    def export_formats(self) -> tuple[ExportFormat, ...]:
        return tuple(ExportFormat(item) for item in self.default_formats)

    @property
    def format_summary(self) -> str:
        return "、".join(EXPORT_LABEL[item].split("（")[0] for item in self.export_formats)

    @property
    def terms(self) -> tuple[str, ...]:
        raw = self.redact_terms.replace("，", ",").replace("\n", ",")
        return tuple(part.strip() for part in raw.split(",") if len(part.strip()) >= 2)


def prefs_path(data_dir: Path) -> Path:
    return Path(data_dir) / FILE_NAME


def default_preferences() -> Preferences:
    return Preferences()


def _coerce(raw: dict[str, Any]) -> Preferences:
    """按字段逐个取，类型不对就用默认值——手改坏一个键不影响其它键。"""
    base = Preferences()
    values: dict[str, Any] = {}
    for name, default in asdict(base).items():
        value = raw.get(name, default)
        if isinstance(default, bool):
            values[name] = value if isinstance(value, bool) else default
        elif isinstance(default, int):
            values[name] = value if isinstance(value, int) and not isinstance(value, bool) else default
        elif isinstance(default, float):
            values[name] = float(value) if isinstance(value, (int, float)) else default
        elif isinstance(default, tuple):
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                values[name] = tuple(value)
            elif isinstance(value, str):
                values[name] = (value,)
            else:
                values[name] = default
        else:
            values[name] = value if isinstance(value, str) else default
    return Preferences(**values).normalized()


def load(data_dir: Path) -> Preferences:
    path = prefs_path(data_dir)
    if not path.is_file():
        return default_preferences()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("preferences unreadable (%s), falling back to defaults", exc)
        return default_preferences()
    if not isinstance(raw, dict):
        log.warning("preferences is not an object, falling back to defaults")
        return default_preferences()
    return _coerce(raw)


def save(data_dir: Path, prefs: Preferences) -> Preferences:
    """写盘。目录不存在就建；写失败只记日志，不让设置页崩掉。"""
    cleaned = prefs.normalized()
    path = prefs_path(data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(cleaned)
        payload["default_formats"] = list(cleaned.default_formats)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        log.warning("preferences save failed: %s", exc)
    return cleaned


def update(data_dir: Path, **changes: Any) -> Preferences:
    """读-改-写。给页面用：一次只动几个字段，其余保持原样。"""
    current = load(data_dir)
    return save(data_dir, replace(current, **changes))


def formats_or_default(values: Iterable[str]) -> tuple[ExportFormat, ...]:
    chosen = tuple(ExportFormat(item) for item in values if item in {f.value for f in ExportFormat})
    return chosen or DEFAULT_FORMATS
