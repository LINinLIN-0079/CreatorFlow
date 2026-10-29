"""测试共用夹具。

原则：测试里**绝不**读真实 `.env`、绝不联网、绝不写仓库内的 data/logs。
一律用 `load_settings(dotenv="")` + tmp_path 覆盖路径。
"""

from __future__ import annotations

import os

import pytest

from config.settings import load_settings

ENV_PREFIX = "CREATORFLOW_"


@pytest.fixture()
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """清空所有 CREATORFLOW_* 环境变量，保证用例之间互不污染。"""
    for name in [n for n in os.environ if n.startswith(ENV_PREFIX)]:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture()
def settings(clean_env: pytest.MonkeyPatch, tmp_path):
    """一套完整可用的配置，所有路径都落在 tmp_path。"""
    clean_env.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "data" / "test.db"))
    clean_env.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    clean_env.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))
    return load_settings(dotenv="")


@pytest.fixture()
def repo(settings):
    """建好表、指向 tmp_path 的 Repository。"""
    from storage.repository import Repository

    repository = Repository(settings.db_path)
    repository.init()
    return repository


@pytest.fixture()
def db_path(settings):
    """裸库路径，供需要绕过仓库直写 SQL 的用例使用。"""
    from storage import database

    database.init_db(settings.db_path)
    return settings.db_path
