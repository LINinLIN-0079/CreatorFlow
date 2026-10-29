"""统一枚举：全项目**唯一**的取值口径。

规则（`docs/plan/05-decisions.md` §2 F2、F7）：
枚举名与取值自始至终不得改动，也不得新增取值。SQLite 的 CHECK 白名单与本文件
必须逐字一致——两边任何一处改动都要同步，`tests/test_storage.py` 会交叉核对。

相对 `01 §8` 的 14 类 LLM 错误，单人版按 `06 §4.2` 收敛为 **8 类**；
被砍掉的那几类由 `classify_llm_error()` 映射到最近的一类，不丢信息。
"""

from __future__ import annotations

from enum import StrEnum


class ProjectType(StrEnum):
    """场景类型：只影响提示词里的领域提示，不改变流程（三示例共用一套引擎）。"""

    intangible_heritage = "intangible_heritage"
    local_tourism = "local_tourism"
    cultural_product = "cultural_product"
    other = "other"


class ContentType(StrEnum):
    short_video_script = "short_video_script"
    social_post = "social_post"
    # 短视频的配套口播文案：一段一段能直接念的稿子，跟分镜一一对应。
    # 单列一类而不是塞进脚本里，是为了让它自己走一遍来源校验与人工审核。
    video_copy = "video_copy"


class ReviewStatus(StrEnum):
    """三值，不可加值。`human_confirmed` 只能由人产生（见 review_service）。"""

    needs_review = "needs_review"
    human_confirmed = "human_confirmed"
    rejected = "rejected"


class ClaimKind(StrEnum):
    factual = "factual"          # 事实性主张：必须有来源
    inference = "inference"      # 推断：可以没有来源，但必须被标出来
    missing_info = "missing_info"  # 资料不足、需要补的项


class TargetType(StrEnum):
    project = "project"
    source = "source"
    strategy = "strategy"
    content = "content"
    claim = "claim"
    export = "export"


class EventAction(StrEnum):
    generated = "generated"
    edited = "edited"
    marked_reviewed = "marked_reviewed"
    exported = "exported"


class ActorType(StrEnum):
    ai = "ai"
    human = "human"
    system = "system"


class Stage(StrEnum):
    strategy = "strategy"
    content = "content"
    claim_check = "claim_check"


class SourceType(StrEnum):
    user_provided = "user_provided"
    # 由视觉模型从图片里转录出来的资料；内容需要人工核对后再引用。
    image_analysis = "image_analysis"
    # 联网检索后由人勾选入库的候选资料；正文里带出处链接。
    web_search = "web_search"
    other = "other"


class LinkStatus(StrEnum):
    candidate = "candidate"
    validated = "validated"


class ExportFormat(StrEnum):
    markdown = "markdown"
    docx = "docx"


class LlmMode(StrEnum):
    live = "live"
    mock = "mock"
    replay = "replay"


class IssueCode(StrEnum):
    """程序发现的校验问题。**不能**用"静默丢弃"代替记录。"""

    source_id_not_found = "source_id_not_found"
    source_id_malformed = "source_id_malformed"
    duplicate_claim_merged = "duplicate_claim_merged"
    model_emitted_review_status = "model_emitted_review_status"
    claim_without_source = "claim_without_source"
    empty_model_field = "empty_model_field"
    missing_information_detected = "missing_information_detected"


class LlmErrorClass(StrEnum):
    """8 类（单人版）。UI 提示与重试策略都按这个分派。"""

    CONFIG_MISSING = "CONFIG_MISSING"
    AUTH = "AUTH"
    TIMEOUT = "TIMEOUT"
    RATE_LIMIT = "RATE_LIMIT"
    INVALID_JSON = "INVALID_JSON"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    EMPTY_RESPONSE = "EMPTY_RESPONSE"
    UNKNOWN = "UNKNOWN"


RETRYABLE_ERRORS = frozenset(
    {LlmErrorClass.TIMEOUT, LlmErrorClass.RATE_LIMIT, LlmErrorClass.EMPTY_RESPONSE}
)

# 推荐给用户的中文提示（UI 与日志共用一份，避免两处口径不一致）
ERROR_HINTS_ZH: dict[LlmErrorClass, str] = {
    LlmErrorClass.CONFIG_MISSING: "未配置模型密钥，已切换离线演示模式",
    LlmErrorClass.AUTH: "密钥无效或无权限，请检查 CREATORFLOW_LLM_API_KEY",
    LlmErrorClass.TIMEOUT: "模型响应超时，可重试或缩短资料",
    LlmErrorClass.RATE_LIMIT: "调用过于频繁，正在重试",
    LlmErrorClass.INVALID_JSON: "模型输出不是合法 JSON，正在尝试修复",
    LlmErrorClass.SCHEMA_MISMATCH: "模型输出结构不符合要求，正在尝试修复",
    LlmErrorClass.EMPTY_RESPONSE: "模型返回空内容，正在重试",
    LlmErrorClass.UNKNOWN: "未知错误，已记录日志",
}

# 01 §8 的 14 类 → 本文件 8 类；保留映射便于日志里仍能看到细粒度原因
_LEGACY_MAP: dict[str, LlmErrorClass] = {
    "CONFIG_MISSING": LlmErrorClass.CONFIG_MISSING,
    "AUTH": LlmErrorClass.AUTH,
    "RATE_LIMIT": LlmErrorClass.RATE_LIMIT,
    "TIMEOUT": LlmErrorClass.TIMEOUT,
    "EMPTY_RESPONSE": LlmErrorClass.EMPTY_RESPONSE,
    "INVALID_JSON": LlmErrorClass.INVALID_JSON,
    "SCHEMA_MISMATCH": LlmErrorClass.SCHEMA_MISMATCH,
    # 以下 6 类在单人版里并入最近的类别
    "NETWORK": LlmErrorClass.TIMEOUT,
    "SERVER_ERROR": LlmErrorClass.UNKNOWN,
    "INVALID_REQUEST": LlmErrorClass.UNKNOWN,
    "CONTENT_FILTER": LlmErrorClass.UNKNOWN,
    "CASSETTE_MISS": LlmErrorClass.CONFIG_MISSING,
    "DB_ERROR": LlmErrorClass.UNKNOWN,
}


def classify_llm_error(name: str) -> LlmErrorClass:
    """把（可能更细的）错误名收敛到 8 类之一；未知一律 UNKNOWN。"""
    return _LEGACY_MAP.get(name.upper(), LlmErrorClass.UNKNOWN)
