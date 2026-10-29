"""门禁 G0 的自动化部分：没有密钥也必须能启动。

对应 `docs/plan/06-solo-scope.md` §6 G0 与 §4「无密钥可启动」硬约束。
"""

from __future__ import annotations

import sys

import pytest

from config.logging_conf import redact
from config.settings import SettingsError, load_settings


def test_没有密钥也能加载配置(clean_env: pytest.MonkeyPatch) -> None:
    settings = load_settings(dotenv="")

    assert settings.effective_mode == "mock"
    assert settings.llm_configured is False
    assert "离线演示" in settings.mode_reason


def test_声明live但无密钥自动降级并给出原因(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CREATORFLOW_LLM_MODE", "live")

    settings = load_settings(dotenv="")

    assert settings.llm_mode == "live"
    assert settings.effective_mode == "mock"
    assert "未配置" in settings.mode_reason


def test_有密钥时保持live(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CREATORFLOW_LLM_MODE", "live")
    clean_env.setenv("CREATORFLOW_LLM_API_KEY", "sk-test-key-not-real")

    settings = load_settings(dotenv="")

    assert settings.effective_mode == "live"
    assert settings.mode_reason == ""  # 正常模式不应该有降级说明


def test_运行期目录会被创建(settings) -> None:
    assert not settings.db_path.parent.exists()

    settings.ensure_dirs()

    assert settings.db_path.parent.is_dir()
    assert settings.export_dir.is_dir()
    assert settings.log_dir.is_dir()


def test_解释器版本闸门放行当前解释器(settings) -> None:
    # 版本闸门在 load_settings 内部触发：能加载出 Settings 就说明 3.12.x 校验通过
    assert settings.python_version == ".".join(str(p) for p in sys.version_info[:3])
    assert settings.python_version.startswith("3.12.")


def test_非法日志级别给出中文原因(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CREATORFLOW_LOG_LEVEL", "LOUD")

    with pytest.raises(SettingsError) as excinfo:
        load_settings(dotenv="")

    assert "CREATORFLOW_LOG_LEVEL" in str(excinfo.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("key is sk-abcdefgh12345678", "key is ***"),
        ("Authorization: Bearer abc.def.ghi", "Authorization: ***"),
        ("nothing secret here", "nothing secret here"),
    ],
)
def test_密钥脱敏正则(raw: str, expected: str) -> None:
    assert redact(raw) == expected


def test_脱敏会带走配置里的真实密钥值(clean_env: pytest.MonkeyPatch) -> None:
    secret = "plain-secret-without-prefix"
    clean_env.setenv("CREATORFLOW_LLM_API_KEY", secret)

    settings = load_settings(dotenv="")

    assert redact(f"call failed with {secret}", settings.api_key) == "call failed with ***"
