"""配置层：全项目**唯一**读取环境变量的地方。

设计口径：

- 只认 `CREATORFLOW_*` 前缀，其余环境变量一概不读。
- 任何一项缺失都给默认值，**绝不因为缺 key 而启动失败**（门禁 G0）。
- `.env` 只作兜底：真实环境变量优先（`os.environ.setdefault`），因此临时改一个值
  不必动 `.env`。
- 路径一律相对仓库根解析，避免"从哪个目录启动"改变行为。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from config.providers import AUTH_STYLES, PROVIDER_KEYS, get_provider

# 两个根目录：一个可写、一个只读。
# 源码运行时它们是同一个；打包成 exe（PyInstaller）后不一样——`__file__` 落在
# 临时解压目录（_MEIPASS），进程一退就删。若拿它当 ROOT，用户的 data/ 每次启动
# 都是新的，等于每次都丢库。所以：
#   ROOT   —— 可写：data/ exports/ logs/ .env 都落在这里（exe 旁边的文件夹）
#   BUNDLE —— 只读：examples/*.json 这类随包发布的资源
if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
    BUNDLE = Path(getattr(sys, "_MEIPASS", ROOT))
else:
    ROOT = Path(__file__).resolve().parent.parent
    BUNDLE = ROOT

REQUIRED_PYTHON = (3, 12)
LLM_MODES = ("live", "mock", "replay")
CASSETTE_MODES = ("replay", "record", "off")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
# 数据目录指针文件：放 ROOT（exe 旁边 / 仓库根）。内容是 `{"data_dir": "..."}`。
# 为什么不用 preferences.json：那个文件本身就住在数据目录里，搬目录时先有鸡还是先有蛋。
HOME_FILE = "creatorflow.home"
# 联网检索的服务形状。`none` = 关闭（默认）：不联网也能跑完整流程。
# deepseek / tavily 用各自的请求体；custom 走"OpenAI 兼容的 /search"式 POST {query}。
SEARCH_PROVIDERS = ("none", "deepseek", "tavily", "custom")
# 各服务商的默认检索地址。面板里"检索端点"留空时用它，
# 这样"选个服务 → 应用"就能用，不必先知道端点。
# 注意：deepseek 这一条是按 OpenAI 兼容形状推断的（官方检索路径若不同，用户手填覆盖）。
SEARCH_DEFAULT_ENDPOINTS = {
    # 官方文档：POST /v1/tools/search（body 用 query + count，返回 results[]）
    "deepseek": "https://api.deepseek.com/v1/tools/search",
    "tavily": "https://api.tavily.com/search",
}
_TRUE = {"1", "true", "yes", "on"}

# 数值配置的合法区间：（字段名，环境变量，人话区间，下界，上界）。
# 上界与 llm_client.MAX_TOKENS_CEILING=8000 对齐，否则截断放宽时会凭空"缩水"。
_RANGES: tuple[tuple[str, str, str, float, float], ...] = (
    ("timeout_s", "CREATORFLOW_LLM_TIMEOUT_S", "1–600 秒", 1, 600),
    ("max_attempts", "CREATORFLOW_LLM_MAX_ATTEMPTS", "1–5 次", 1, 5),
    ("backoff_base_s", "CREATORFLOW_LLM_BACKOFF_BASE_S", "0–30 秒", 0, 30),
    ("temperature", "CREATORFLOW_LLM_TEMPERATURE", "0–2", 0, 2),
    ("max_tokens", "CREATORFLOW_LLM_MAX_TOKENS", "1–8000", 1, 8000),
    ("search_max_results", "CREATORFLOW_SEARCH_MAX_RESULTS", "1–20", 1, 20),
)


class SettingsError(RuntimeError):
    """配置值本身不可用（非法取值 / 解释器版本不对）。缺 key 不属于此类。"""


def _key(name: str) -> str:
    return f"CREATORFLOW_{name}"


def _get(name: str, default: str = "") -> str:
    raw = os.environ.get(_key(name))
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


def _int(name: str, default: int) -> int:
    raw = _get(name)
    if raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise SettingsError(f"{_key(name)} 必须是整数，当前值：{raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = _get(name)
    if raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise SettingsError(f"{_key(name)} 必须是小数，当前值：{raw!r}") from exc


def _bool(name: str, default: bool) -> bool:
    raw = _get(name)
    if raw == "":
        return default
    return raw.lower() in _TRUE


def _choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    """大小写不敏感地匹配一个枚举值，返回 `allowed` 里的**规范写法**。"""
    raw = _get(name, default)
    lowered = raw.lower()
    for option in allowed:
        if option.lower() == lowered:
            return option
    raise SettingsError(
        f"{_key(name)} 只能是 {'/'.join(allowed)} 之一，当前值：{raw!r}"
    )


def _optional_choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    """同 `_choice`，但**允许留空**，空串表示"不覆盖、按服务商档案走"。"""
    raw = _get(name, default)
    if raw == "":
        return ""
    lowered = raw.lower()
    for option in allowed:
        if option.lower() == lowered:
            return option
    raise SettingsError(
        f"{_key(name)} 只能是 {'/'.join(allowed)} 之一（或留空），当前值：{raw!r}"
    )


def _load_dotenv(path: Path) -> None:
    """极简 .env 解析：KEY=VALUE、支持 # 注释与两端引号。

    故意不依赖 python-dotenv——这里只需要 20 行，少一个依赖就少一个失败点。
    已存在的真实环境变量**不会被覆盖**。
    """
    if not path.is_file():
        return
    for line_no, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if not name:
            continue
        # 只接受本项目前缀（S-06）：`.env` 里写 PATH / PYTHONPATH 之类会把任意变量
        # 注入进程，等于让一个文本文件改写启动环境。
        if not name.startswith("CREATORFLOW_"):
            continue
        os.environ.setdefault(name, value)


def _validate_ranges(settings: Settings) -> None:
    """把只做类型转换的数值配置再卡上范围。

    超出范围的配置不会在启动时报错，只会在真正调用模型/检索时变成难懂的服务端 400
    （例如 max_tokens=0、temperature=9）。这里提前失败，并指出是哪个环境变量。
    """
    for attr, env, label, low, high in _RANGES:
        value = getattr(settings, attr)
        if not low <= value <= high:
            raise SettingsError(f"{env} 必须在 {label} 之间，当前值：{value!r}")


def _check_python() -> None:
    if sys.version_info[:2] != REQUIRED_PYTHON:
        current = ".".join(str(p) for p in sys.version_info[:3])
        raise SettingsError(
            f"本项目要求 Python {REQUIRED_PYTHON[0]}.{REQUIRED_PYTHON[1]}.x，"
            f"当前解释器是 {current}。请执行 `uv venv --python 3.12` 后重试。"
        )


def home_file() -> Path:
    """数据目录指针文件的完整路径。"""
    return ROOT / HOME_FILE


def read_home_dir() -> Path | None:
    """读用户选的数据目录；文件缺失或损坏一律当作"没设置"。

    绝不因为一个几行的指针文件读不懂就启动失败——那是把自己锁在门外。
    """
    try:
        payload = json.loads(home_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    raw = payload.get("data_dir") if isinstance(payload, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    directory = Path(raw.strip()).expanduser()
    return directory if directory.is_absolute() else (ROOT / directory)


def set_data_dir(directory: Path | str) -> Path:
    """把数据目录写进指针文件，返回绝对路径。

    只写指针、不动数据：调用方应当**先**把旧数据复制过去（`storage_service.migrate_data`），
    再调这里。顺序反了，界面会在复制完成前先指向空目录。
    """
    target = Path(str(directory)).expanduser()
    if not target.is_absolute():
        target = (ROOT / target).resolve()
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".creatorflow-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise SettingsError(f"这个目录写不进去：{target}（{exc.strerror or exc}）") from exc
    home_file().write_text(
        json.dumps({"data_dir": str(target)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


@dataclass(frozen=True, slots=True)
class Settings:
    """冻结的配置快照。运行期只读，改配置=改环境变量后重启。"""

    root: Path
    python_version: str

    # 模型
    llm_mode: str
    base_url: str
    # 服务商档案 key（见 config/providers.py）。`auto` = 按 base_url 的域名反推。
    # 它决定三件事：地址补全用哪段路径、首次请求带哪些可选参数、认证头怎么写。
    llm_provider: str
    # 认证头覆盖：留空 = 按服务商档案（国内基本都是 Bearer）。
    llm_auth_style: str
    # 额外请求头，`k1:v1,k2:v2` 形式（给需要 Referer/Title 之类的中转网关用）。
    llm_extra_headers: str
    # 密钥不进 repr（日志/调试里折叠对象时不会顺带打出来）。
    api_key: str = field(repr=False)
    model: str
    vision_model: str
    timeout_s: int
    max_attempts: int
    backoff_base_s: float
    temperature: float
    max_tokens: int
    json_mode: bool
    no_think: bool
    json_schema: bool
    attach_sources: bool
    cassette_dir: Path
    cassette_mode: str

    # 存储与日志
    db_path: Path
    export_dir: Path
    log_dir: Path
    upload_dir: Path
    # 用户自选的数据目录（指针文件里的值）；None = 用程序目录下的 data/。
    data_home: Path | None
    log_level: str
    debug: bool

    # 以下三组是通用 OpenAI 兼容网关的预留位（视觉模型 / 联网检索）。
    # 当前版本只有"消息 → 图谱"这一条链路，界面不再暴露它们；保留是为了不改动
    # 700 行的连接面板与 llm_probe，也让以后接多模态时有地方挂。
    search_provider: str
    search_endpoint: str
    search_api_key: str = field(repr=False)
    search_max_results: int

    # ── 派生属性 ─────────────────────────────────────────────
    @property
    def data_dir(self) -> Path:
        """数据目录 = 数据库所在目录。偏好、上传原件都跟着它走。"""
        return self.db_path.parent

    @property
    def effective_vision_model(self) -> str:
        """图片分析用的模型：没单独配就用主模型。"""
        return self.vision_model or self.model

    @property
    def search_endpoint_resolved(self) -> str:
        """实际会去请求的地址：没填就用服务商的默认地址。

        面板里「检索端点」的 placeholder 写的是"留空用服务的默认地址"，
        所以这里必须真的兜底，否则"选了服务但没填端点"会被当成没开启。
        """
        return (self.search_endpoint or SEARCH_DEFAULT_ENDPOINTS.get(self.search_provider, "")).strip()

    @property
    def search_enabled(self) -> bool:
        return self.search_provider != "none" and bool(self.search_endpoint_resolved)

    @property
    def llm_configured(self) -> bool:
        """live 模式所需的最小条件：有 key。"""
        return bool(self.api_key)

    @property
    def effective_mode(self) -> str:
        """实际生效的模式：声明 live 但没 key 时降级为 mock。"""
        if self.llm_mode == "live" and not self.llm_configured:
            return "mock"
        return self.llm_mode

    @property
    def mode_reason(self) -> str:
        """给界面横幅用的一句话说明；正常模式返回空串。"""
        if self.llm_mode == "live" and not self.llm_configured:
            return f"未配置 {_key('LLM_API_KEY')}，已自动切换为离线演示模式"
        if self.effective_mode == "mock":
            return "不联网，用固定样例走完整流程（配置密钥后可切换真实模型）"
        if self.effective_mode == "replay":
            return f"录制回放模式：夹具目录 {self.cassette_dir}"
        return ""

    @property
    def log_file(self) -> Path:
        return self.log_dir / "creatorflow.jsonl"

    def ensure_dirs(self) -> None:
        """创建运行期目录。数据目录缺失是最常见的启动失败原因，这里一次性兜住。"""
        for directory in (self.db_path.parent, self.export_dir, self.log_dir, self.upload_dir):
            directory.mkdir(parents=True, exist_ok=True)


def load_settings(dotenv: Path | str | None = None) -> Settings:
    """读取配置。传入 `dotenv=""` 可跳过 .env（测试用）。"""
    _check_python()
    if dotenv is None:
        _load_dotenv(ROOT / ".env")
    elif str(dotenv) != "":
        _load_dotenv(Path(dotenv))

    def _path(name: str, default: str) -> Path:
        value = Path(_get(name, default))
        return value if value.is_absolute() else (ROOT / value)

    # 用户选过数据目录就以它为准；环境变量仍然可以逐项覆盖（DB_PATH / UPLOAD_DIR）。
    home = read_home_dir()
    default_db = "data/creatorflow.db" if home is None else str(home / "creatorflow.db")
    default_upload = "data/uploads" if home is None else str(home / "uploads")

    # 先定服务商，再定"没写地址/模型时用什么默认值"：只配
    # `CREATORFLOW_LLM_PROVIDER=zhipu` + 密钥 就应该能跑，不必再记住
    # 智谱的地址是 `/api/paas/v4` 而不是 `/v1`。
    provider_key = _choice("LLM_PROVIDER", "auto", PROVIDER_KEYS)
    profile = get_provider(provider_key)
    default_base = (
        profile.base_url
        if profile is not None and profile.base_url
        else "https://api.deepseek.com/v1"
    )
    default_model = (
        profile.chat_models[0]
        if profile is not None and profile.chat_models
        else "deepseek-chat"
    )

    settings = Settings(
        root=ROOT,
        python_version=".".join(str(p) for p in sys.version_info[:3]),
        llm_mode=_choice("LLM_MODE", "mock", LLM_MODES),
        llm_provider=provider_key,
        llm_auth_style=_optional_choice("LLM_AUTH_STYLE", "", AUTH_STYLES),
        llm_extra_headers=_get("LLM_EXTRA_HEADERS"),
        base_url=_get("LLM_BASE_URL", default_base).rstrip("/"),
        api_key=_get("LLM_API_KEY"),
        model=_get("LLM_MODEL", default_model),
        vision_model=_get("VISION_MODEL"),
        timeout_s=_int("LLM_TIMEOUT_S", 60),
        max_attempts=_int("LLM_MAX_ATTEMPTS", 3),
        backoff_base_s=_float("LLM_BACKOFF_BASE_S", 0.8),
        temperature=_float("LLM_TEMPERATURE", 0.4),
        max_tokens=_int("LLM_MAX_TOKENS", 4000),
        json_mode=_bool("LLM_JSON_MODE", True),
        # 思考型模型（Qwen3 等）开思考时 json_object 会返回空 content，必须前置 /no_think
        no_think=_bool("LLM_NO_THINK", False),
        # 本地 Ollama 支持 response_format=json_schema：把 pydantic 的 schema 交给它，
        # 小模型就不会把 key 写错（实测 8B 会把 text 写成 message）。DeepSeek 不支持，默认关。
        json_schema=_bool("LLM_JSON_SCHEMA", False),
        # 生成完内容后，再问模型一次"每条主张是哪份资料支持的"（只填候选来源，不等于已核实）。
        # 本地 8B 在长提示里几乎不写来源，拆成单独一轮才写得出来；云端默认不开，省一次调用。
        attach_sources=_bool("LLM_ATTACH_SOURCES", False),
        cassette_dir=_path("LLM_CASSETTE_DIR", "tests/fixtures/llm"),
        cassette_mode=_choice("LLM_CASSETTE_MODE", "replay", CASSETTE_MODES),
        db_path=_path("DB_PATH", default_db),
        export_dir=_path("EXPORT_DIR", "exports"),
        log_dir=_path("LOG_DIR", "logs"),
        upload_dir=_path("UPLOAD_DIR", default_upload),
        data_home=home,
        log_level=_choice("LOG_LEVEL", "INFO", LOG_LEVELS),
        debug=_bool("DEBUG", False),
        search_provider=_choice("SEARCH_PROVIDER", "none", SEARCH_PROVIDERS),
        search_endpoint=_get("SEARCH_ENDPOINT"),
        search_api_key=_get("SEARCH_API_KEY"),
        search_max_results=_int("SEARCH_MAX_RESULTS", 5),
    )
    _validate_ranges(settings)
    return settings
