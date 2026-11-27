"""可选的密钥持久化：把 API Key 存在**本机**，下次启动自动读。

为什么不放进 `data/settings.json`：
那个文件是"偏好"，会被人随手打开改；密钥是凭据，混在一起等于把密码写在便签上夹进说明书。
所以单独一个 `data/credentials.json`，只存一个字段，职责单一。

三条边界，写在这里比写在文档里更难违反：
1. **默认不启用**：不点「记住密钥」就永远只有内存里的一份，关掉标签页即失效。
2. **明说要害**：文件是明文的，同机的其他程序/人读得到；界面上必须直说，不粉饰。
3. **一键可删**：关掉开关就删文件，不做"只是不再使用"的暧昧状态。

读取优先级（从高到低）：本次会话输入 → `.env` / 环境变量 → 本机保存。
环境变量优先于保存的文件，是因为 `.env` 是部署者的显式配置；
临时在界面里改的 key 又优先于它，方便现场试另一家服务商。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from config.logging_conf import get_logger

log = get_logger(__name__)

FILE_NAME = "credentials.json"


@dataclass(frozen=True)
class StoredKey:
    api_key: str
    saved_at: str = ""

    @property
    def masked(self) -> str:
        return mask(self.api_key)


def credentials_path(data_dir: Path) -> Path:
    return Path(data_dir) / FILE_NAME


def mask(key: str) -> str:
    """只露头尾：`sk-…abcd`。界面上永远不回显原值。"""
    cleaned = (key or "").strip()
    if not cleaned:
        return "（空）"
    if len(cleaned) <= 8:
        return cleaned[:2] + "…"
    return f"{cleaned[:4]}…{cleaned[-4:]}"


def load(data_dir: Path) -> StoredKey | None:
    """读已保存的密钥。文件不存在/读坏/字段空，一律当作"没有保存"。"""
    path = credentials_path(data_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("credentials unreadable (%s), ignored", exc)
        return None
    if not isinstance(raw, dict):
        return None
    key = raw.get("api_key")
    if not isinstance(key, str) or not key.strip():
        return None
    saved_at = raw.get("saved_at") if isinstance(raw.get("saved_at"), str) else ""
    return StoredKey(api_key=key.strip(), saved_at=saved_at)


def save(data_dir: Path, api_key: str) -> StoredKey | None:
    """把密钥写到本机。空 key 视为"清除"。返回写入后的记录（失败返回 None）。"""
    cleaned = (api_key or "").strip()
    if not cleaned:
        clear(data_dir)
        return None

    path = credentials_path(data_dir)
    payload = {
        "api_key": cleaned,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "warning": "明文保存，仅供本机使用；不要提交到版本库或发给他人。",
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # 尽力收紧权限：POSIX 下有效；Windows 上 chmod 基本是空操作，
        # 所以界面上仍然要写"明文"，不能靠这一行当安全承诺。
        try:
            os.chmod(path, 0o600)
        except OSError:  # pragma: no cover - 某些文件系统不支持
            pass
    except OSError as exc:
        log.warning("credentials save failed: %s", exc)
        return None
    return StoredKey(api_key=cleaned, saved_at=str(payload["saved_at"]))


def clear(data_dir: Path) -> bool:
    """删除已保存的密钥。返回是否真的删掉了文件。"""
    path = credentials_path(data_dir)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:  # pragma: no cover - 权限问题极少见
        log.warning("credentials clear failed: %s", exc)
        return False


def exists(data_dir: Path) -> bool:
    return credentials_path(data_dir).is_file()
