"""提示词模块与注册表（01 §9）。

三条铁律写在这里，而不是写在提示词文档里就完事：
1. 模板里**不允许**出现 `review_status` / `human_confirmed` / `reviewer_note`，
   渲染后还要再断言一次——模型没有审核权，不给它这个字段名，它就不会去编。
2. 版本号跟着模板走：模板语义一变就 +1，并把 `prompt_sha256` 落进 `prompt_run`，
   这样"这份内容是哪个版本的提示词生成的"永远答得出来。
3. 三个场景共用同一套模板，只通过 `SCENARIO_HINTS` 注入领域提示。
   场景差异若靠复制模板实现，"一套引擎"就成了空话。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from string import Template

from core.enums import ContentType, ProjectType
from core.schemas import Project, SourceDocument, StrategyDraft

Message = dict[str, str]

# 出现在渲染结果里就说明提示词把审核权交给了模型（01 §9 / 需求书 §7 第 132 行）
FORBIDDEN_TERMS: tuple[str, ...] = ("review_status", "human_confirmed", "reviewer_note")

SOURCE_CONTENT_LIMIT = 1500

COMMON_RULES = """
通用约束（必须遵守，违反视为回答无效）：
1. 只使用「资料来源」里给出的信息说话；资料里没有的时间、票价、材质、规格、销量、获奖、传承人姓名，一律不要写。
2. 引用资料时原样使用给定的 source_id（如 S1、S2），不要自造编号，也不要把 S1 改写成「第一份资料」。
3. 资料不足以支撑某项内容时，把它写进 missing_information，并在主张里把 claim_kind 标成 missing_info，不要用常识补全。
4. 不要输出任何审核状态字段（审核由程序与人工完成）；你的字段集里没有这类字段，多写会被程序判为无效。
5. 不要承诺或预测播放量、转化率、游客数、销量等结果数字。
6. 输出必须是**单个 JSON 对象**，不要 Markdown 代码块、不要解释性前后缀。
"""

SCENARIO_HINTS: dict[ProjectType, str] = {
    ProjectType.intangible_heritage: (
        "场景：非遗传播。优先讲工序、材料、时间成本这些可被验证的细节；"
        "不要编造传承谱系、师承关系与荣誉头衔；避免「千年传承」「匠心」这类无法核实的宏大措辞。"
    ),
    ProjectType.local_tourism: (
        "场景：地方文旅。读者会照着你的文案安排行程，因此开放时间、票价、交通班次、预约方式"
        "必须逐条对应 source_id；不确定就写进 missing_information，不要用「一般」「大概」含糊过去。"
    ),
    ProjectType.cultural_product: (
        "场景：文创产品。讲清材质、尺寸、工艺、价格、售后与授权状态；"
        "不要写「防水」「不掉色」「高级感」这类未检测或纯主观的断言；不得暗示非遗传承人或官方机构背书。"
    ),
    ProjectType.other: "场景：通用传播。仍然遵守「只使用给定资料」的底线。",
}

CONTENT_TYPE_HINTS: dict[ContentType, str] = {
    ContentType.short_video_script: (
        "产出 60 秒竖屏短视频脚本（9:16，抖音 / 视频号语境）。要求：\n"
        "- 分镜 8–12 个，总时长控制在 55–60 秒；每个分镜必须写清 visual（景别 + 主体动作 + 字幕贴纸 + 转场）、"
        "vo（口播，25–60 字，能直接念出来）、on_screen（屏幕文字，≤14 字）、duration_s（4–8 秒）。\n"
        "- 开头 3 秒必须给钩子：提问、反差或具体数字，不要先自我介绍。\n"
        "- 结尾必须给一个明确的行动指引（在哪看、问什么、什么时候来）。\n"
        "- body 是完整可拍的脚本，500–900 字：先写一段「60 秒结构」（几镜、每镜干什么、总时长），"
        "再按「镜 1 / 镜 2 …」逐镜写画面与口播，最后写拍摄与剪辑注意（机位、口播语速、BGM、字幕样式）。"
    ),
    ContentType.social_post: (
        "产出可直接发布的一条社交平台文案：标题 + 正文（150–400 字）+ 话题标签（hashtags）。"
        "正文要写具体信息（尺寸、材质、价格、流程、时间地点），不要只写形容词。"
    ),
    ContentType.video_copy: (
        "产出上面短视频脚本的配套口播文案（能直接对着分镜念的逐段稿子）。要求：\n"
        "- 段数与脚本分镜一一对应（每段给 shot_no 与 duration_s），至少 4 段。\n"
        "- 每段 speech 30–70 字，只用短句、一口气能念完；必须说出具体事实"
        "（尺寸、材质、价格、流程、时间地点），而不是口号。\n"
        "- 不写画面描述、不写「这一段讲什么」的说明，就是能直接念的台词。\n"
        "- body 是完整口播稿，350–700 字：第 1 段是 3 秒钩子，中间逐段推进，"
        "最后一段是行动指引 + 「具体以官方发布为准」这类风险提示。"
    ),
}

_SYSTEM_COMMON = """你是中文传播策划助手，为一个地方文化 / 文旅 / 文创项目设计可执行、可核对的传播内容。
你的输出会被程序逐字段校验，字段名必须与要求完全一致，不得增加额外字段。
"""

STRATEGY_SYSTEM = (
    _SYSTEM_COMMON
    + """
本轮任务：产出传播策略。要求：
- objective：一句话说清这次传播要达成什么（可衡量，但不写虚假数字承诺）。
- audience_insights：3–5 条受众判断，每条必须带 is_assumption 布尔值；来自资料的事实标 false，推论标 true。
- key_messages：2–4 条核心信息，priority 从 1 开始递增。
- content_pillars：2–4 个内容支柱，每个给 name 与 angle。
- channel_plan：按给定平台逐个给 cadence（发布节奏）与 note。
- execution_checklist：4–8 步可执行动作，给 step / owner / due_hint。
- missing_information：缺什么资料才能让方案更扎实（字符串数组，可为空）。
"""
    + COMMON_RULES
)

CONTENT_SYSTEM = (
    _SYSTEM_COMMON
    + """
本轮任务：按给定策略产出**一类**内容草稿，并在 claims 里逐条列出内容中的事实性主张。
- 每条 claim 给：text（主张原文，尽量短）、evidence_text（来自哪句资料）、
  candidate_source_ids（资料里真实存在的 source_id 数组）、claim_kind（factual / assumption / missing_info）。
- 不要在正文里写「已核实」「据官方确认」这类结论性表述。
- body 是给人直接拿去用的成品，**不允许**用「本条视频讲清了…」「这段口播介绍了…」这类元描述代替正文；
  每个分镜、每一段都要落到具体信息（尺寸、材质、价格、流程、时间地点）。
- 长度是硬要求：短视频脚本 body ≥ 500 字、口播文案 body ≥ 350 字、社交文案 body ≥ 150 字。
  短了程序会判不合格并要求重写。
- claims 与正文里的事实句一一对应，最多 12 条；正文没写的事实不要列成 claim。
"""
    + COMMON_RULES
)

REPAIR_SYSTEM = (
    _SYSTEM_COMMON
    + """
上一轮输出没有通过程序校验。请**只输出修正后的完整 JSON 对象**，字段集与要求完全一致。
不要新增原文没有的事实，不要输出任何审核状态字段，不要解释你改了什么。
"""
    + COMMON_RULES
)

_STRATEGY_USER = """项目名称：$project_name
场景：$scenario_name
背景：$background
传播目标：$goals
目标受众：$audiences
发布平台：$platforms
语气要求：$tone
限制条件：$constraints

$scenario_hint

资料来源（共 $source_count 条，source_id 必须原样引用）：
$sources_block

请按 JSON 输出传播策略，字段：objective, audience_insights, key_messages,
content_pillars, channel_plan, execution_checklist, missing_information。
"""

_CONTENT_USER = """$content_type_hint

项目名称：$project_name
场景：$scenario_name
$scenario_hint
传播目标：$goals
目标受众：$audiences
语气要求：$tone
限制条件：$constraints
发布平台：$platforms

已确认的传播策略（摘要）：
$strategy_block

资料来源（共 $source_count 条，source_id 必须原样引用）：
$sources_block

请按 JSON 输出内容草稿，字段：title, body, structured_sections, claims。
$shape_hint
"""

_REPAIR_USER = """上面的输出无法被解析或字段不合规。校验错误：$errors

请只输出修正后的完整 JSON 对象，不要 Markdown 代码块。
"""


@dataclass(frozen=True, slots=True)
class PromptSpec:
    module: str
    version: str
    system: str
    user: str

    @property
    def fingerprint(self) -> str:
        raw = (self.system + "\x00" + self.user).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def render_system(self, variables: dict[str, str]) -> str:
        return Template(self.system).safe_substitute(variables)


# 检索与研究（"AI 搜索 → 读正文 → 总结"）用到的两个模板。
# 它们不参与"生成方案/内容"，所以不喂 project 的长字段，只吃 question 与网页正文。
_RESEARCH_PLAN_SYSTEM = """你是检索策略助手。给你一个要查证的问题和传播场景，产出 1-3 条中文检索词。

要求：
1. 每条不超过 30 个字，像人在搜索框里输入的那样；
2. 优先具体可核查的词：地名、机构名、时间、价格、活动名；
3. 不要把整句话原样当检索词，要拆成更容易命中资料的短语；
4. 只输出一个 JSON 对象，不要 Markdown 代码块。

输出格式：{"queries": ["检索词1", "检索词2"]}"""

_RESEARCH_PLAN_USER = """场景：$scenario_name（项目：$project_name）

要查证的问题：
$question"""

_RESEARCH_SUMMARY_SYSTEM = """你是资料整理助手。下面给你若干网页正文，每段以 [W编号] 开头，并附有链接。

请**只依据这些正文**回答用户的问题，输出一个 JSON 对象：
- summary：200-400 字，直接回答问题，写清"据资料"；
- key_points：3-6 条可直接引用的要点，每条不超过 80 字；
- caveats：正文里没讲清、互相矛盾、或明显是宣传口径的地方（没有就给空数组）；
- used_ids：你实际用到的 [W编号]，例如 ["W1", "W3"]。

硬要求：
1. 不许补写正文里没有的数字、日期、价格、人名；
2. 不许把推测写成事实，不确定的内容放进 caveats；
3. 只输出 JSON，不要 Markdown 代码块。"""

_RESEARCH_SUMMARY_USER = """用户的问题：
$question

网页正文：
$web_block"""


def _scenario_name(project_type: ProjectType) -> str:
    return {
        ProjectType.intangible_heritage: "非遗传播",
        ProjectType.local_tourism: "地方文旅",
        ProjectType.cultural_product: "文创产品",
        ProjectType.other: "通用",
    }[project_type]


def _split_items(text: str, separators: str = "；;、，,") -> list[str]:
    import re

    parts = re.split(f"[{re.escape(separators)}]", text)
    return [part.strip() for part in parts if part.strip()]


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    for mark in "。！？!?":
        index = cleaned.find(mark)
        if 0 < index < 120:
            return cleaned[: index + 1]
    return cleaned[:120] + ("…" if len(cleaned) > 120 else "")


def sources_block(sources: list[SourceDocument] | tuple[SourceDocument, ...]) -> str:
    lines: list[str] = []
    for source in sources:
        content = source.content if len(source.content) <= SOURCE_CONTENT_LIMIT else (
            source.content[:SOURCE_CONTENT_LIMIT] + "…（已截断）"
        )
        flag = "【演示数据】" if source.is_demo_data else ""
        lines.append(f"[{source.source_id}] {source.title}{flag}\n{content}")
    return "\n\n".join(lines) if lines else "（无资料）"


def strategy_block(strategy: StrategyDraft) -> str:
    messages = "；".join(item.text for item in strategy.key_messages) or "（未给出）"
    pillars = "；".join(f"{item.name}（{item.angle}）" for item in strategy.content_pillars) or "（未给出）"
    return (
        f"目标：{strategy.objective}\n"
        f"核心信息：{messages}\n"
        f"内容支柱：{pillars}\n"
        f"待补信息：{'；'.join(strategy.missing_information) or '（无）'}"
    )


_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec("strategy", "strategy_v1", STRATEGY_SYSTEM, _STRATEGY_USER),
    PromptSpec("video_script", "video_script_v1", CONTENT_SYSTEM, _CONTENT_USER),
    PromptSpec("social_post", "social_post_v1", CONTENT_SYSTEM, _CONTENT_USER),
    PromptSpec("video_copy", "video_copy_v1", CONTENT_SYSTEM, _CONTENT_USER),
    PromptSpec("claim_repair", "claim_repair_v1", REPAIR_SYSTEM, _REPAIR_USER),
    PromptSpec("research_plan", "research_plan_v1", _RESEARCH_PLAN_SYSTEM, _RESEARCH_PLAN_USER),
    PromptSpec(
        "research_summary", "research_summary_v1", _RESEARCH_SUMMARY_SYSTEM, _RESEARCH_SUMMARY_USER
    ),
)


class PromptRegistry:
    """模块 → 模板。`render()` 出去的消息已经过禁词断言。"""

    def __init__(self, specs: tuple[PromptSpec, ...] = _SPECS) -> None:
        self._specs = {spec.module: spec for spec in specs}

    def modules(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def spec(self, module: str) -> PromptSpec:
        try:
            return self._specs[module]
        except KeyError as exc:
            raise KeyError(f"未注册的提示词模块：{module}（可用：{'、'.join(self._specs)}）") from exc

    def version(self, module: str) -> str:
        return self.spec(module).version

    def fingerprint(self, module: str) -> str:
        return self.spec(module).fingerprint

    def render(
        self,
        module: str,
        *,
        project: Project,
        sources: list[SourceDocument] | tuple[SourceDocument, ...],
        strategy: StrategyDraft | None = None,
        content_type: ContentType | None = None,
        platform: str = "",
        errors: str = "",
        extra: dict[str, str] | None = None,
    ) -> list[Message]:
        spec = self.spec(module)
        if module in ("video_script", "social_post", "video_copy") and content_type is None:
            content_type = ContentType(module)
        variables = {
            "project_name": project.name,
            "scenario_name": _scenario_name(project.project_type),
            "scenario_hint": SCENARIO_HINTS[project.project_type],
            "background": project.background or "（未提供）",
            "goals": project.goals or "（未提供）",
            "audiences": project.audiences or "（未提供）",
            "platforms": project.platforms or "（未提供）",
            "tone": project.tone or "（未提供）",
            "constraints": project.content_constraints or "（未提供）",
            "sources_block": sources_block(sources),
            "source_count": str(len(sources)),
            "content_type_hint": CONTENT_TYPE_HINTS.get(content_type, "") if content_type else "",
            "strategy_block": strategy_block(strategy) if strategy else "（尚未生成策略，请只依据资料与项目信息）",
            "shape_hint": self._shape_hint(content_type),
            "errors": errors or "（未提供）",
        }
        if extra:
            # 检索研究类模板吃的是 question / web_block 这类额外变量，
            # 统一并进来，避免给 render() 造第二套参数表。
            variables.update({k: str(v) for k, v in extra.items()})
        system = Template(spec.system).safe_substitute(variables)
        user = Template(spec.user).safe_substitute(variables)
        rendered = f"{system}\n{user}"
        for term in FORBIDDEN_TERMS:
            if term in rendered:
                raise AssertionError(
                    f"提示词 {spec.version} 渲染出了 {term!r}：审核状态不由模型产出（01 §9）"
                )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def render_repair(self, *, errors: str) -> list[Message]:
        spec = self.spec("claim_repair")
        variables = {"errors": errors}
        return [
            {"role": "system", "content": Template(spec.system).safe_substitute(variables)},
            {"role": "user", "content": Template(spec.user).safe_substitute(variables)},
        ]

    @staticmethod
    def _shape_hint(content_type: ContentType | None) -> str:
        if content_type is ContentType.short_video_script:
            return (
                'structured_sections 必须是 {"shots": [{"no": 1, "duration_s": 6, "visual": "…", '
                '"vo": "…", "on_screen": "…"}]}；shots 8–12 个，每镜必含五个字段，'
                "duration_s 取 4–8，vo 25–60 字，on_screen ≤14 字。"
            )
        if content_type is ContentType.social_post:
            return 'structured_sections 必须是 {"hashtags": ["#话题1", "#话题2"]}。'
        if content_type is ContentType.video_copy:
            return (
                'structured_sections 必须是 {"segments": [{"no": 1, "speech": "…", '
                '"duration_s": 6, "shot_no": 1}]}；segments ≥ 4 段且每段 speech 30–70 字，'
                "shot_no 逐段与视频脚本的分镜号对应。"
            )
        return ""


def platform_of(project: Project) -> str:
    """取第一个平台作为"主平台"，仅用于提示词提示语。"""
    items = _split_items(project.platforms)
    return items[0] if items else ""


DEFAULT_REGISTRY = PromptRegistry()

