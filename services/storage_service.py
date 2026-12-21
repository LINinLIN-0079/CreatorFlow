"""导入原件落盘与数据目录迁移。

两件事分开讲：

1. **原件**：导入的文件本身存一份在 `upload_dir/<年-月>/`。数据库里只记相对路径，
   所以整个数据目录搬走时附件跟着走，不用改任何一行记录。
2. **迁移**：换数据目录时把旧目录的库、偏好、附件复制过去。只复制、不删除——
   出问题时旧目录还在，退回只需要删掉 `creatorflow.home`。
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from core.ids import new_id, utcnow
from core.schemas import Attachment
from storage.repository import Repository

# Windows 文件名里不能出现的字符 + 控制字符。名字只用于人看，路径用 sha256 前缀保证唯一。
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_NAME = 80


def safe_name(filename: str) -> str:
    """把用户给的文件名压成一个能落盘的名字（保留可读性）。"""
    base = Path(str(filename or "file")).name
    cleaned = _UNSAFE.sub("_", base).strip(" .")
    if len(cleaned) > _MAX_NAME:
        stem, dot, suffix = cleaned.rpartition(".")
        cleaned = (stem[: _MAX_NAME - len(suffix) - 1] + dot + suffix) if dot else cleaned[:_MAX_NAME]
    return cleaned or "file"


def store_original(repo: Repository, settings, filename: str, data: bytes, message_id: str) -> Attachment:
    """把导入的原文件存一份并记进库。同一个文件重复导入不会多占空间。"""
    digest = hashlib.sha256(data).hexdigest()
    existing = repo.find_attachment(message_id, digest)
    if existing is not None:
        return existing

    month = datetime.now(timezone.utc).strftime("%Y-%m")
    folder = Path(settings.upload_dir) / month
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / f"{digest[:12]}-{safe_name(filename)}"
    if not stored.exists():
        stored.write_bytes(data)

    attachment = Attachment(
        id=new_id("attachment"),
        message_id=message_id,
        filename=str(filename or stored.name)[-200:],
        stored_name=f"{month}/{stored.name}",
        sha256=digest,
        size_bytes=len(data),
        kind=Path(str(filename)).suffix.lower().lstrip(".")[:20],
        created_at=utcnow(),
    )
    return repo.add_attachment(attachment)


def attachment_path(settings, attachment: Attachment) -> Path:
    """附件在磁盘上的真实位置（`stored_name` 是相对 `upload_dir` 的）。"""
    return Path(settings.upload_dir) / attachment.stored_name


def migrate_data(
    old_dir: Path | str, new_dir: Path | str, *, db_name: str = "creatorflow.db"
) -> dict[str, int]:
    """把旧数据目录复制到新目录。返回各部分的条数，供界面如实报告。

    数据库用 `sqlite3.backup()` 而不是拷贝文件：WAL 里可能还有没合并进主文件的内容，
    直接 copy 会丢最近的写入。`db_name` 允许换名（`CREATORFLOW_DB_PATH` 可以把它叫别的）。
    """
    old = Path(old_dir)
    new = Path(new_dir)
    new.mkdir(parents=True, exist_ok=True)
    counts = {"db": 0, "preferences": 0, "uploads": 0}

    old_db = old / db_name
    if old_db.is_file():
        new_db = new / db_name
        with sqlite3.connect(old_db) as source, sqlite3.connect(new_db) as target:
            source.backup(target)
        counts["db"] = 1

    old_prefs = old / "settings.json"  # services.preferences.FILE_NAME
    if old_prefs.is_file() and old_prefs.resolve() != (new / old_prefs.name).resolve():
        shutil.copy2(old_prefs, new / old_prefs.name)
        counts["preferences"] = 1

    old_uploads = old / "uploads"
    if old_uploads.is_dir():
        for item in old_uploads.rglob("*"):
            if not item.is_file():
                continue
            target = new / "uploads" / item.relative_to(old_uploads)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            counts["uploads"] += 1
    return counts
