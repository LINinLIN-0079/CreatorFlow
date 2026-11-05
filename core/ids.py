"""ID 与时间：全项目唯一的生成方式。

- **ID**：`{prefix}_{uuid4().hex[:16]}`。文本主键而非自增，好处是示例 JSON、日志、
  导出文件名里出现同一个 ID 时可以直接对照，也不依赖插入顺序。
- **时间**：库里一律存 ISO-8601 **UTC 文本**（`2026-10-29T11:45:54+00:00`），
  字典序即时间序，导出与 SQL 排序都不用转换。
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

ID_PREFIX: dict[str, str] = {
    "project": "prj",
    "source": "src",
    "strategy": "stg",
    "content": "cnt",
    "claim": "clm",
    "review": "rev",
    "prompt": "prm",
    "export": "exp",
    "issue": "iss",
}


def new_id(kind: str) -> str:
    """按类别生成 ID。类别必须已登记，避免出现两套前缀。"""
    try:
        prefix = ID_PREFIX[kind]
    except KeyError as exc:  # pragma: no cover - 属于编程错误
        raise KeyError(f"未登记的 ID 类别：{kind!r}，可选：{sorted(ID_PREFIX)}") from exc
    return f"{prefix}_{uuid4().hex[:16]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_db_time(value: datetime) -> str:
    """datetime → 库里的 ISO-8601 UTC 文本（秒级，够用且短）。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def local_time(value: datetime) -> datetime:
    """库里的时间都是 UTC；显示给人看时要换成这台机器的本地时区（否则差 8 小时）。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone()


def from_db_time(value: str) -> datetime:
    """库里的文本 → 带时区 datetime。手改过的数据也尽量不炸。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
