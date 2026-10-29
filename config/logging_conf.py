"""日志层：JSON-lines 落盘 + 控制台 + 密钥脱敏。

为什么自己写而不是用现成库：需求只有三件事——一行一个 JSON、出错能复盘、
密钥永不出现在任何文件里。二十几行比一个依赖更可靠。

脱敏是**过滤级**的：进入 handler 之前的 `record.msg/args` 已被重写，
因此文件、控制台、以及任何后续 handler 都拿不到原文。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from config.settings import Settings

# 常见密钥形态：OpenAI/DeepSeek 的 sk-、以及任何 Bearer 头
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)bearer\s+\S+"),
)
_configured = False


def redact(text: str, secret: str = "") -> str:
    """把文本里的密钥替换成 `***`。`secret` 是当前配置里那个具体值。"""
    out = text if isinstance(text, str) else str(text)
    if secret and len(secret) >= 6:
        out = out.replace(secret, "***")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("***", out)
    return out


class _RedactFilter(logging.Filter):
    def __init__(self, secret: str = "") -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.msg, self._secret)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(redact(str(a), self._secret) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: redact(str(v), self._secret) for k, v in record.args.items()}
        return True


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)[-2000:]
        return json.dumps(payload, ensure_ascii=False)


def _safe_console() -> None:
    """控制台可能是 GBK：中文日志不能把程序打崩。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def setup_logging(settings: Settings) -> logging.Logger:
    """初始化根 logger，可重复调用（只生效一次）。"""
    global _configured
    logger = logging.getLogger("creatorflow")
    if _configured:
        return logger

    settings.log_dir.mkdir(parents=True, exist_ok=True)
    _safe_console()

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    redact_filter = _RedactFilter(settings.api_key)

    file_handler = logging.FileHandler(settings.log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(JsonLineFormatter())
    file_handler.addFilter(redact_filter)
    root.addHandler(file_handler)

    console_handler = logging.StreamHandler(stream=sys.stderr)
    console_handler.setLevel(getattr(logging, settings.log_level, logging.INFO))
    console_handler.setFormatter(
        logging.Formatter("%(levelname)s %(name)s | %(message)s")
    )
    console_handler.addFilter(redact_filter)
    root.addHandler(console_handler)

    # 第三方库太吵：只留警告
    for noisy in ("httpx", "httpcore", "urllib3", "watchdog"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True
    logger.debug(
        "logging ready: file=%s level=%s mode=%s debug=%s",
        settings.log_file,
        settings.log_level,
        settings.effective_mode,
        settings.debug,
    )
    return logger


def get_logger(name: str = "creatorflow") -> logging.Logger:
    return logging.getLogger(name)
