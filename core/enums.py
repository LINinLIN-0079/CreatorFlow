"""全项目唯一的取值口径。

重构后的域只有一件事：**把一段消息变成可核对的结构化信息，再连成图谱**。
因此这里的枚举也只剩四类东西——实体类型、关系类型、审核状态、导出格式。

规矩：
- 枚举名与取值一旦落库就不再改；SQLite 的 CHECK 白名单与本文件逐字一致
  （`tests/test_storage.py` 会交叉核对）。
- 中文标签只用于显示与提示词，**不落库**；落库的永远是英文码。
"""

from __future__ import annotations

from enum import StrEnum


# ── 消息 ────────────────────────────────────────────────────────────────
class Channel(StrEnum):
    """消息怎么进来的。只影响界面上的小标签，不改变后续任何一步。"""

    paste = "paste"      # 粘贴一段文字
    file = "file"        # 上传 .txt / .md / .json / .csv
    batch = "batch"      # 一次粘贴多行，每行一条
    demo = "demo"        # 内置示例（界面会明确标"演示"）
    manual = "manual"    # 手工新建（预留）


class MessageStatus(StrEnum):
    imported = "imported"    # 已导入，未提取
    extracted = "extracted"  # 已提取，待人工审核
    reviewed = "reviewed"    # 审核完成（无论采纳多少条）


# ── 实体与关系 ──────────────────────────────────────────────────────────
class EntityType(StrEnum):
    person = "person"
    organization = "organization"
    place = "place"
    event = "event"
    concept = "concept"
    object = "object"
    time = "time"
    quantity = "quantity"
    other = "other"


class RelationType(StrEnum):
    part_of = "part_of"
    participates = "participates"
    located_in = "located_in"
    owns = "owns"
    influences = "influences"
    causes = "causes"
    related = "related"
    opposes = "opposes"


ENTITY_LABEL: dict[EntityType, str] = {
    EntityType.person: "人物",
    EntityType.organization: "组织",
    EntityType.place: "地点",
    EntityType.event: "事件",
    EntityType.concept: "概念",
    EntityType.object: "物品",
    EntityType.time: "时间",
    EntityType.quantity: "数量",
    EntityType.other: "其他",
}

# ── 图谱只在六个"点样"的类型上建节点 ─────────────────────────────────────
# 时间 / 数量 / 其他 是**属性**：它们对一条事实有意义，单独拿出来当节点只会把图撑成蜘蛛网。
# 这几个取值仍然保留在枚举里，因为旧库里已经有这些行、并且抽取结果要能原样展示；
# 只是在构图那一步被跳过（见 services/graph_service.py 的 _build_nodes）。
GRAPH_ENTITY_TYPES: tuple[EntityType, ...] = (
    EntityType.person,
    EntityType.organization,
    EntityType.place,
    EntityType.event,
    EntityType.concept,
    EntityType.object,
)
ATTRIBUTE_ENTITY_TYPES: tuple[EntityType, ...] = (
    EntityType.time,
    EntityType.quantity,
    EntityType.other,
)


def is_graph_type(etype: EntityType) -> bool:
    """这一类实体要不要单独成点。"""
    return etype in GRAPH_ENTITY_TYPES

RELATION_LABEL: dict[RelationType, str] = {
    RelationType.part_of: "属于",
    RelationType.participates: "参与",
    RelationType.located_in: "位于",
    RelationType.owns: "拥有",
    RelationType.influences: "影响",
    RelationType.causes: "导致",
    RelationType.related: "相关",
    RelationType.opposes: "对立",
}

# 模型更愿意照着中文抄，所以提示词里给的是中文标签，落库前在这里翻回码。
LABEL_TO_ENTITY: dict[str, EntityType] = {v: k for k, v in ENTITY_LABEL.items()}
LABEL_TO_RELATION: dict[str, RelationType] = {v: k for k, v in RELATION_LABEL.items()}

# 模型常见同义词（写 "人" 而不是 "人物"）。归一化只做这一层，不做语义猜测。
ENTITY_ALIASES: dict[str, EntityType] = {
    "人": EntityType.person,
    "人名": EntityType.person,
    "机构": EntityType.organization,
    "公司": EntityType.organization,
    "单位": EntityType.organization,
    "地点": EntityType.place,
    "地名": EntityType.place,
    "位置": EntityType.place,
    "活动": EntityType.event,
    "概念": EntityType.concept,
    "术语": EntityType.concept,
    "物品": EntityType.object,
    "产品": EntityType.object,
    "时间": EntityType.time,
    "日期": EntityType.time,
    "数字": EntityType.quantity,
    "数量": EntityType.quantity,
    "其他": EntityType.other,
}

RELATION_ALIASES: dict[str, RelationType] = {
    "属于": RelationType.part_of,
    "隶属": RelationType.part_of,
    "参与": RelationType.participates,
    "参加": RelationType.participates,
    "位于": RelationType.located_in,
    "在": RelationType.located_in,
    "拥有": RelationType.owns,
    "持有": RelationType.owns,
    "影响": RelationType.influences,
    "作用于": RelationType.influences,
    "导致": RelationType.causes,
    "引起": RelationType.causes,
    "相关": RelationType.related,
    "关联": RelationType.related,
    "对立": RelationType.opposes,
    "冲突": RelationType.opposes,
}


def parse_entity_type(raw: str) -> EntityType:
    """把模型写的中文/英文类型收敛到枚举；认不出来一律 other，不丢实体。"""
    text = (raw or "").strip()
    if not text:
        return EntityType.other
    lowered = text.lower()
    for item in EntityType:
        if item.value == lowered:
            return item
    return LABEL_TO_ENTITY.get(text) or ENTITY_ALIASES.get(text) or EntityType.other


def parse_relation_type(raw: str) -> RelationType:
    text = (raw or "").strip()
    if not text:
        return RelationType.related
    lowered = text.lower()
    for item in RelationType:
        if item.value == lowered:
            return item
    return LABEL_TO_RELATION.get(text) or RELATION_ALIASES.get(text) or RelationType.related


# ── 审核 ────────────────────────────────────────────────────────────────
class ReviewStatus(StrEnum):
    """三值，不可加值。`approved` 只能由人产生（模型契约里根本没这个字段）。"""

    needs_review = "needs_review"
    approved = "approved"
    rejected = "rejected"


class TargetType(StrEnum):
    message = "message"
    entity = "entity"
    relation = "relation"
    node = "node"
    edge = "edge"
    export = "export"


class EventAction(StrEnum):
    imported = "imported"
    extracted = "extracted"
    edited = "edited"
    approved = "approved"
    rejected = "rejected"
    merged = "merged"
    exported = "exported"
    reset = "reset"


class ActorType(StrEnum):
    ai = "ai"
    human = "human"
    system = "system"


class Stage(StrEnum):
    extract = "extract"
    review = "review"
    graph = "graph"
    export = "export"


# ── 导出 ────────────────────────────────────────────────────────────────
class ExportFormat(StrEnum):
    markdown = "markdown"
    json = "json"
    csv = "csv"
    mermaid = "mermaid"
    html = "html"
    graphml = "graphml"


EXPORT_LABEL: dict[ExportFormat, str] = {
    ExportFormat.markdown: "Markdown（人读报告）",
    ExportFormat.json: "JSON（结构化数据）",
    ExportFormat.csv: "CSV（表格，可用 Excel 打开）",
    ExportFormat.mermaid: "Mermaid（可贴进文档的图）",
    ExportFormat.html: "HTML（单文件交互图谱）",
    ExportFormat.graphml: "GraphML（Gephi / yEd 可读）",
}

EXPORT_SUFFIX: dict[ExportFormat, str] = {
    ExportFormat.markdown: ".md",
    ExportFormat.json: ".json",
    ExportFormat.csv: ".csv",
    ExportFormat.mermaid: ".mmd",
    ExportFormat.html: ".html",
    ExportFormat.graphml: ".graphml",
}


# ── 模型错误 ────────────────────────────────────────────────────────────
class LlmMode(StrEnum):
    live = "live"
    mock = "mock"
    replay = "replay"


class IssueCode(StrEnum):
    """程序发现的校验问题。**不能**用"静默丢弃"代替记录。"""

    quote_not_found = "quote_not_found"
    relation_endpoint_missing = "relation_endpoint_missing"
    duplicate_entity_merged = "duplicate_entity_merged"
    model_emitted_review_status = "model_emitted_review_status"
    empty_model_field = "empty_model_field"


class LlmErrorClass(StrEnum):
    """8 类。UI 提示与重试策略都按这个分派。"""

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
    LlmErrorClass.TIMEOUT: "模型响应超时，可重试或缩短消息",
    LlmErrorClass.RATE_LIMIT: "调用过于频繁，正在重试",
    LlmErrorClass.INVALID_JSON: "模型输出不是合法 JSON，正在尝试修复",
    LlmErrorClass.SCHEMA_MISMATCH: "模型输出结构不符合要求，正在尝试修复",
    LlmErrorClass.EMPTY_RESPONSE: "模型返回空内容，正在重试",
    LlmErrorClass.UNKNOWN: "未知错误，已记录日志",
}

_LEGACY_MAP: dict[str, LlmErrorClass] = {
    "CONFIG_MISSING": LlmErrorClass.CONFIG_MISSING,
    "AUTH": LlmErrorClass.AUTH,
    "RATE_LIMIT": LlmErrorClass.RATE_LIMIT,
    "TIMEOUT": LlmErrorClass.TIMEOUT,
    "EMPTY_RESPONSE": LlmErrorClass.EMPTY_RESPONSE,
    "INVALID_JSON": LlmErrorClass.INVALID_JSON,
    "SCHEMA_MISMATCH": LlmErrorClass.SCHEMA_MISMATCH,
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
