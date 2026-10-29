"""两条来自用户真机实测的回归：重复生成撞唯一键、失败后界面停在"正在生成"。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from config.settings import load_settings
from core.enums import ContentType, LlmErrorClass, Stage
from core.schemas import Project
from services import content_service
from services.errors import ServiceError
from services.llm_client import LlmAttempt, LlmError, LlmRunMeta
from tests.factories import make_content, make_project, make_source


class _AlwaysFailingLlm:
    """每次都失败，用来复现"同一版本号被重复尝试"。"""

    def __init__(self) -> None:
        self.keys: list[str] = []

    def generate_json(self, module: str, *, idempotency_key: str, **_: object):
        self.keys.append(idempotency_key)
        meta = LlmRunMeta(
            module=module,
            stage=Stage.content,
            prompt_version="video_script_v2",
            prompt_sha256="0" * 64,
            model_name="deepseek-chat",
            mode="mock",
            request_hash="1" * 64,
            idempotency_key=idempotency_key,
        )
        attempt = LlmAttempt(
            number=1,
            status="failed",
            error_class=LlmErrorClass.SCHEMA_MISMATCH,
            latency_ms=5,
            response_text="太单薄",
        )
        raise LlmError(
            LlmErrorClass.SCHEMA_MISMATCH,
            "模型这次写得太单薄，重写后仍不达标",
            attempts=(attempt,),
            meta=meta,
        )


def _env(monkeypatch, tmp_path: Path) -> None:
    for name in [n for n in os.environ if n.startswith("CREATORFLOW_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CREATORFLOW_DB_PATH", str(tmp_path / "cf.db"))
    monkeypatch.setenv("CREATORFLOW_EXPORT_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("CREATORFLOW_LOG_DIR", str(tmp_path / "logs"))


def test_连续两次失败生成不会撞_prompt_run_的唯一键(monkeypatch, tmp_path) -> None:
    """版本号在失败时不前进，若 idempotency_key 只由版本号构成，
    第二次尝试就会踩 UNIQUE(idempotency_key, attempt)，用户看到的是 sqlite3.IntegrityError。"""
    _env(monkeypatch, tmp_path)
    settings = load_settings(dotenv="")
    repo = _repo(settings)
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    llm = _AlwaysFailingLlm()
    with pytest.raises(ServiceError):
        content_service.generate_content(
            project.id, ContentType.short_video_script, repo=repo, llm=llm
        )
    # 第二次：这一行以前会抛 sqlite3.IntegrityError
    with pytest.raises(ServiceError):
        content_service.generate_content(
            project.id, ContentType.short_video_script, repo=repo, llm=llm
        )

    assert len(llm.keys) == 2
    assert llm.keys[0] != llm.keys[1], "两次独立生成的幂等键必须不同"


def _repo(settings):
    from storage.repository import Repository

    repo = Repository(settings.db_path)
    repo.init()
    return repo


def test_生成失败后界面不会停在正在生成(monkeypatch, tmp_path) -> None:
    _env(monkeypatch, tmp_path)
    settings = load_settings(dotenv="")
    repo = _repo(settings)
    project = make_project()
    repo.create_project(project)
    repo.add_source(make_source(project.id, "S1"))

    # 口播稿现在挂在脚本下面，所以先落一版脚本（按钮只在这一页出现）
    script = make_content(
        project.id,
        ContentType.short_video_script,
        structured_sections={
            "shots": [
                {
                    "no": 1,
                    "duration_s": 5.0,
                    "timecode": "00:00-00:05",
                    "shot_size": "特写",
                    "visual": "手部特写拿起帆布包",
                    "vo": "先别急着下单",
                    "audio": "轻快钢琴 + 鼓点",
                    "on_screen": "先看这四个数",
                },
                {
                    "no": 2,
                    "duration_s": 5.0,
                    "timecode": "00:05-00:10",
                    "shot_size": "全景",
                    "visual": "全景展示包体与吊牌",
                    "vo": "包带长六十厘米",
                    "audio": "轻快钢琴 + 鼓点",
                    "on_screen": "",
                },
            ]
        },
    )
    repo.add_content(script)

    def _boom(*_args, **_kwargs):
        raise ServiceError("模型这次写得太单薄（口播文案正文只有 241 字），重写后仍不达标")

    monkeypatch.setattr("ui.editor_page.generate_content", _boom)

    app = AppTest.from_file(str(Path("app.py").resolve()), default_timeout=30)
    app.run()
    app.session_state["creatorflow_project_id"] = project.id
    app.sidebar.radio[0].set_value("③ 内容编辑与审核").run()

    labels = [button.label for button in app.button]
    app.button[labels.index("按这一版分镜生成口播文案")].click().run()

    assert not app.exception
    assert any("生成失败" in item.value for item in app.error)
    status_labels = [status.label for status in app.status]
    assert any("生成失败" in label for label in status_labels), status_labels
    assert not any("正在生成" in label for label in status_labels), status_labels
    assert "error" in [status.state for status in app.status]
