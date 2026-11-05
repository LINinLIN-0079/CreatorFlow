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
    assert "不联网" in settings.mode_reason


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


def test_检索密钥与异常栈也会被脱敏(tmp_path):
    """S-07：搜索密钥不是对话密钥，异常栈也不走 record.msg。"""
    import io
    import json
    import logging

    from config.logging_conf import JsonLineFormatter, _RedactFilter

    convo = "sk-conversation-1234567890"
    search = "tvly-search-secret-abcdef"
    flt = _RedactFilter(convo, search)
    formatter = JsonLineFormatter(flt.scrub)
    record = logging.LogRecord(
        "creatorflow", logging.ERROR, __file__, 1, "key=%s", (search,), None
    )
    try:
        raise RuntimeError(f"upstream echoed {convo}")
    except RuntimeError:
        import sys

        record.exc_info = sys.exc_info()
    flt.filter(record)
    line = formatter.format(record)
    assert convo not in line and search not in line
    assert "***" in line
    payload = json.loads(line)
    assert "***" in payload["exc"]


@pytest.mark.parametrize(
    ("env_name", "raw"),
    [
        ("CREATORFLOW_LLM_MAX_TOKENS", "0"),
        ("CREATORFLOW_LLM_TEMPERATURE", "9"),
        ("CREATORFLOW_LLM_TIMEOUT_S", "0"),
        ("CREATORFLOW_LLM_MAX_ATTEMPTS", "6"),
        ("CREATORFLOW_SEARCH_MAX_RESULTS", "0"),
    ],
)
def test_数值配置超出范围在启动时就报中文原因(
    clean_env: pytest.MonkeyPatch, env_name: str, raw: str
) -> None:
    """F-16：这些值原先只在真正请求模型时变成难懂的服务端 400。"""
    clean_env.setenv(env_name, raw)

    with pytest.raises(SettingsError) as excinfo:
        load_settings(dotenv="")

    message = str(excinfo.value)
    assert env_name in message
    assert "必须在" in message and "当前值" in message


def test_数值配置在范围内时照常加载(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CREATORFLOW_LLM_MAX_TOKENS", "8000")
    clean_env.setenv("CREATORFLOW_LLM_TEMPERATURE", "0")

    settings = load_settings(dotenv="")

    assert settings.max_tokens == 8000
    assert settings.temperature == 0


def test_env_只注入本项目前缀的变量(clean_env: pytest.MonkeyPatch, tmp_path) -> None:
    """S-06：.env 里写 PATH / PYTHONPATH 不能改写启动环境。"""
    import os

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "CREATORFLOW_LOG_LEVEL=DEBUG\nPATH=C:/evil\nPYTHONPATH=C:/evil\n",
        encoding="utf-8",
    )

    settings = load_settings(dotenv=dotenv)

    assert settings.log_level == "DEBUG"
    assert os.environ["PATH"] != "C:/evil"
    assert "PYTHONPATH" not in os.environ or os.environ["PYTHONPATH"] != "C:/evil"


def test_配置对象的_repr_不带密钥(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("CREATORFLOW_LLM_API_KEY", "sk-secret-abcdef123456")
    clean_env.setenv("CREATORFLOW_SEARCH_API_KEY", "sk-search-abcdef123456")
    settings = load_settings(dotenv="")

    shown = repr(settings)

    assert "sk-secret" not in shown and "sk-search" not in shown
    assert "api_key=" not in shown