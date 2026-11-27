"""pytest 公共夹具：一个临时库、一套指向临时目录的配置。

刻意不用 `CREATORFLOW_DB_PATH` 之外的全局改动：测试之间必须互不影响，
否则"跑全部通过、单跑失败"这种事故就会从这里长出来。
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.settings import load_settings  # noqa: E402
from core.enums import Channel  # noqa: E402
from services.ingest_service import Draft, import_messages  # noqa: E402
from storage.repository import Repository  # noqa: E402


@pytest.fixture()
def settings(tmp_path):
    """真实配置 + 全部路径改到 tmp：读配置的逻辑照跑，落盘只落在临时目录。"""
    base = load_settings(dotenv="")
    return dataclasses.replace(
        base,
        db_path=tmp_path / "test.db",
        export_dir=tmp_path / "exports",
        log_dir=tmp_path / "logs",
        upload_dir=tmp_path / "uploads",
        cassette_dir=tmp_path / "cassettes",
    )


@pytest.fixture()
def repo(settings):
    repository = Repository(settings.db_path)
    repository.init()
    return repository


@pytest.fixture()
def llm(settings):
    from services.llm_factory import build_llm

    return build_llm(settings)


@pytest.fixture()
def sample_message(repo):
    text = (
        "云水镇文旅项目推进会（2026年4月12日）\n"
        "青禾文旅发展有限公司提出「慢行环线」方案，起点在云水镇码头。\n"
        "林岚老师说，云水镇老街全长3.2公里，沿街有47处清末民居。"
    )
    return import_messages(
        repo, [Draft(text=text, title="推进会纪要", sender="项目组", channel=Channel.demo)]
    )[0]
