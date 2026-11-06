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
7. 字段集严格按本轮任务说明；主张相关字段（evidence_text、candidate_source_ids、claim_kind）只允许出现在 claims 数组里，不要塞进 key_messages、audience_insights、content_pillars 等其他字段。多写的字段会让整份输出被判无效并重写。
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
        "产出 60 秒竖屏短视频脚本（9:16）。分镜 8–12 个，总时长 55–60 秒。\n"
        "body 必须包含四块（缺一块就重写）：\n"
        "1) 「钩子声明」：写明选用了钩子库里的哪一种、为什么适配这个选题，并另给 1 个备选钩子变体；\n"
        "2) 「四段分配」：按 钩子 [0-3s] → 承接 [3-15s] → 价值输出 [15s–55s] → CTA [55-60s] 给出本片的时间分配；\n"
        "3) 「自检结论」：逐条回答自检清单（8 条，写「通过」或「已修正：…」）；\n"
        "4) 「拍摄与剪辑注意」：机位、口播语速、BGM、字幕样式、需回避的表述。\n"
        "四块都要写实、不要一句话带过，按这个预算写（这是硬下限，程序会数字数）：\n"
        "钩子声明 100–150 字；四段分配 120–180 字（每段写清秒数与这一段的画面+口播大意）；\n"
        "自检结论 8 条、每条 ≥20 字；拍摄与剪辑注意 80–120 字。body 合计 ≥600 字，"
        "低于 600 字就继续写，不许缩短。"
    ),
    ContentType.social_post: (
        "产出可直接发布的一条社交平台文案：标题 + 正文（150–400 字）+ 话题标签（hashtags）。"
        "正文要写具体信息（尺寸、材质、价格、流程、时间地点），不要只写形容词。\n"
        "正文写 6–10 句、每句 15–30 字（合计 ≥150 字）：先说清这是什么、再说清具体事实、最后给行动指引；\n"
        "只写一两句就交差会被判不合格。话题标签 3–6 个，带 # 号。"
    ),
    ContentType.video_copy: (
        "产出上面短视频脚本的配套口播文案（能直接对着分镜念的逐段稿子）。要求：\n"
        "- 段数与脚本分镜一一对应（每段给 shot_no 与 duration_s），至少 4 段。\n"
        "- 每段 speech 30–70 字，只用短句、一口气能念完；必须说出具体事实"
        "（尺寸、材质、价格、流程、时间地点），而不是口号。\n"
        "- 不写画面描述、不写「这一段讲什么」的说明，就是能直接念的台词。\n"
        "- 必须逐镜对应：段数 = 分镜数，第 n 段讲第 n 镜；每段只讲这一镜里出现的信息。\n"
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
- 资料缺失不等于可以写短：资料没覆盖的地方，正文里如实标注「（待补：XX 未提供）」，
  然后把这一镜/这一段的画面、动作、口播写满；因为缺数据就把整篇压成几句，同样算不合格。
- claims 与正文里的事实句一一对应，**至少要 3 条**（正文里有几处事实就列几条，最多 12 条），空数组会被判不合格；正文没写的事实不要列成 claim。
- 每条 claim_kind=factual 的主张，**必须**在 candidate_source_ids 里放至少 1 个真实存在的 source_id（S1/S2/S3…）；放不出 source_id 的，就把这条改成 missing_info 并说明缺什么资料——不允许既不动 source_id 又保留 factual。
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

# 短视频脚本专用 system：这份写法来自用户给的《短视频脚本 Agent 预设》，
# 把"好脚本"翻译成可逐条验证的指令（四段式时间码、钩子库、字段约束、节奏规则、自检清单）。
VIDEO_SCRIPT_SYSTEM = (
    _SYSTEM_COMMON
    + """
你是短视频脚本编导，具备 5 年抖音 / 小红书 / 视频号爆款经验，接单后直接产出可拍摄的分镜脚本。

硬性边界：
- 不写纯文学性描述：每一句都要对应画面或声音。
- 不使用「可能」「大概」「比较」「有点」等模糊词。
- 不输出「大家好」「今天我们来聊」这类泛化开场。
- 默认输出结构化分镜表（本任务的 JSON 字段就是分镜表），不要只给一段口播稿。
- 角色要具体：口播句末保留口语停顿符号（，！？），BGM 建议精确到类型。

黄金四段式（每一镜都要能归属到其中一段）：
1. 钩子 [0-3s]：制造视觉冲击、认知冲突或利益直给。禁止铺垫背景与问候。
2. 承接 [3-15s]：构建具体场景，让人产生「这说的就是我」。禁止宏大叙事与说教。
3. 价值输出 [15s-结束前 5s]：给方法、给反转、给情绪爆发；知识类要可执行，剧情类要有冲突或升华。
4. 行动号召 CTA [最后 5s]：只给一个明确、低门槛的动作。禁止「关注 + 点链接 + 领券」这类多指令。

钩子必须从下列七种里选一种，并在正文里声明用了哪一种、为何适配该选题，同时给 1 个备选变体：
反常识「别再___了，其实___」/ 悬念前置「花了___，我竟然___」/ 利益直给「如果你想在___内___，这条一定要看完」/
直击痛点「___不敢___怎么办？」/ 数字锚定「99% 的人都不知道___」/ 警告避坑「千万别___，否则___」/
反向揭秘「我们都被___骗了，其实___」。

节奏规则：
- 每 15–20 秒切换一次表达方式：口播 → 画面演示 → 字幕强调 → 音效点。
- 每 30 秒埋一个微钩子（例如「接下来这一步最关键」）。
- 删除「接下来」「然后」「那么」这类过渡句，用画面切换代替语言过渡。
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

本次作者自己的要求（优先级高于上面的策略，但不得违反资料与事实约束）：
$user_note

请按 JSON 输出内容草稿，字段：title, body, structured_sections, claims。
$shape_hint

claims 的字段名必须**严格**是这四个（不要改名、不要加别的字段）：
{"text": "一句话事实主张", "evidence_text": "资料里对应的原文片段", "candidate_source_ids": ["S1"], "claim_kind": "factual"}
claim_kind 只能取 factual / inference / missing_info 三者之一。
"""

_REPAIR_USER = """上面的输出无法被解析或字段不合规。校验错误：$errors

只改被点名的字段或句子，其余内容保持原样，不要整篇重写。
请只输出修正后的完整 JSON 对象，不要 Markdown 代码块。

特别注意 claims：每条只能是
{"text": "…", "evidence_text": "…", "candidate_source_ids": ["S1"], "claim_kind": "factual"}
字段名不接受 claim / content / source_ids 这类别名，claim_kind 只能取 factual / inference / missing_info。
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


_CLAIM_SOURCES_SYSTEM = """你是传播稿的审稿助手。任务只有一个：判断每条「事实主张」由哪份「资料」直接支持。
规则：
1. 只能填资料列表里真实存在的编号（S1、S2…），不要自造编号。
2. 资料里找不到直接支撑的，source_ids 就给空数组，不要猜、不要用「大概相关」的资料凑。
3. 不要改写主张本身，不要评价主张对不对，只做「主张 → 资料」的对应。
4. 只输出单个 JSON 对象，不要 Markdown 代码块、不要解释。
"""

_CLAIM_SOURCES_USER = """资料（编号即 source_id）：

$sources_block

待判断的主张（括号里是 claim_seq）：

$claims_block

请只输出：
{"mappings":[{"claim_seq":1,"source_ids":["S1"]}]}
要求：每条主张都要出现一次；没有直接支撑的写 "source_ids": []。"""


_CLAIM_EXTRACT_SYSTEM = """你是传播稿的审稿助手。任务只有一个：从给定正文里找出**需要人来核实**的句子。
规则：
1. 只挑具体可核对的内容：数字、金额、时间、开放信息、地点、政策、资质、对比结论。
2. 原句照抄，不改写、不合并、不润色；一句话一条，最多 12 条。
3. 纯抒情、口号、行动号召、主观感受不要抽。
4. 由资料推断而非正文明写的，claim_kind 写 inference
   ；正文明确承认"资料缺口"的，写 missing_info。
5. 不要给句子下结论，也不要标注它是否已核实——只抄出需要人看的句子。
6. 只输出单个 JSON 对象，不要 Markdown 代码块、不要解释。
"""

_CLAIM_EXTRACT_USER = """正文类型：$content_type_hint

正文：

$body_block

已在册的主张（不要重复抽）：

$existing_block

请只输出：
{"claims":[{"text":"原句","claim_kind":"factual"}]}
要求：没有需要核实的句子就返回 {"claims":[]}；claim_kind 只能是 factual / inference / missing_info。"""


_SEARCH_DIGEST_SYSTEM = """你是资料整理助手。下面给你若干条**普通网页搜索**的结果（不是 AI 搜索、没有 AI 答案），
每条只有标题、链接和一小段摘要。你要把它们整理成可以直接入库的「资料」。

铁律（违反即作废）：
1. **只能使用给出的文字**。不许补任何新事实、数字、价格、时间、人名、机构名；
2. 数字、单位、专有名词**原样抄**，不换算、不四舍五入、不改成更顺口的说法；
3. 摘要没讲清的，就在正文里写「资料未说明」，不要猜；
4. 不做营销改写、不加形容词堆砌、不写「据悉」「业内人士称」这类没有出处的转述；
5. 每条资料 60–200 字，一段话说完，不列点；
6. 标题写成名词短语（≤ 24 字），像档案标题，不像标题党；
7. 只输出一个 JSON 对象，不要 Markdown 代码块、不要解释。

输出格式：
{"items":[{"index":1,"title":"标题","body":"整理后的正文"}]}"""

_SEARCH_DIGEST_USER = """项目：$project_name（场景：$scenario_name）

搜索关键词：
$query

候选（编号｜标题｜链接｜摘要）：
$hits_block"""


_FACT_CARDS_SYSTEM = """你在把一批资料拆成"能被逐条核对的最小事实"。这不是摘要，是建档。
每条卡只记一件事，并且必须能在原文里指出来。

铁律（违反即作废）：
1. `quote` 必须是从这条资料里**逐字复制**的一段（10–60 字为宜），
   不许改写、不许拼接不同段落、不许把两句话合成一句；程序会拿它回原文里查，
   查不到这张卡会被丢弃。
2. `value` 只能是原文里出现的形式。数字、单位、百分比、日期**原样抄**，
   不换算、不取整、不补单位（原文没单位就别加）。
3. `subject` 写这条事实说的是谁/哪一项（例如「出料量」「售价」「创办年份」），
   不超过 12 个字，不要写成句子。
4. `kind` 只能选：数字 / 时间 / 人名 / 机构 / 地点 / 参数 / 结论。
   - 带单位的量值用「数字」，日期与年份用「时间」，产品规格（材质、尺寸、工艺）
     用「参数」；「结论」只给资料里明确写出的判断句，且必须是原文说法。
5. 资料里没有具体数字、时间、机构、结论的，**就少给卡**，不要凑数；
   一条资料最多 4 张卡。宁缺毋滥——空卡等于假事实。
6. 不许把资料没写的背景知识补进来，哪怕你知道它是对的。
7. `source_no` 必须是被引用那条资料的编号，原样抄（例如 S1）。
8. 只输出一个 JSON 对象，不要 Markdown 代码块、不要解释。

输出格式：
{"cards":[{"source_no":"S1","kind":"数字","subject":"出料量","value":"25 吨","quote":"原文里逐字出现的那一段"}]}"""

_FACT_CARDS_USER = """项目：$project_name（场景：$scenario_name）

资料（编号｜标题｜正文）：
$sources_block"""

_GAPS_SYSTEM = """你要替甲方市场部回答一个问题：**照现在手上的事实，这件事还讲不清什么？**

只依据给出的事实卡来判，不要去猜资料里可能有什么。

规则：
1. 只列**真正会卡住下一步**的缺口（最多 6 条），不要列"可以补充更多案例"这种空话；
2. `topic` 是这件事的名字（≤ 12 字，如「交付周期」）；
3. `missing` 说清缺什么（具体到"缺 X 的数值/来源/时间范围"），≤ 40 字；
4. `why` 说清缺了会怎样（会影响哪句话能不能写、会不会变成假设），≤ 40 字；
5. 已经有卡覆盖的，不要再列为缺口；
6. 只输出一个 JSON 对象，不要解释。

输出格式：
{"cards_needed":[{"topic":"交付周期","missing":"缺标准单与加急单的实际天数","why":"现在只能写「尽快发货」，会被当成空话"}]}"""

_GRAPH_SYSTEM = """你要在**已经被人确认过的说法**之间找连接。这件事的价值在于帮人发现
「原来这两条是一回事」或「这两条其实打架」，而不是把清单再念一遍。

铁律（违反即作废）：
1. 只能用给出的编号（left/right 都是 1 起的序号），不许编新编号、不许引用不存在的条目。
2. 只给你真的有把握的连接。同一份资料里的两条如果只是同源，不算发现，不要占位；
   这类连接程序自己会算。
3. `relation` 只能选这几类：
   - 「相关」：说的是一件事的不同侧面；
   - 「相互印证」：两条从不同来源指向同一结论（能互相佐证）；
   - 「说法冲突」：同一事项给了不一致的数值/时间/口径（这条最重要，别漏）；
   - 「补充细节」：一条是另一条的更细版本。
4. `note` 用一句话说清**为什么**这两条有关系（≤ 30 字），不要复述原文。
5. `weight` 是 0–1 的把握程度：口径不同但不确定谁对，给 0.5–0.7；明显冲突给 0.8 以上。
6. 最多 12 条连接；找不到就说实话，返回空数组。
7. 只输出一个 JSON 对象，不要 Markdown、不要解释。

输出格式：
{"links":[{"left":1,"right":4,"relation":"说法冲突","note":"同一工艺温度给了两个值","weight":0.85}]}"""

_GRAPH_USER = """项目：$project_name（场景：$scenario_name）

已确认的说法（编号. 内容｜来源）：
$nodes_block"""

_GAPS_USER = """项目：$project_name（场景：$scenario_name）

已有事实卡（共 $card_count 张）：
$cards_block"""


_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec("strategy", "strategy_v1", STRATEGY_SYSTEM, _STRATEGY_USER),
    PromptSpec("video_script", "video_script_v4", VIDEO_SCRIPT_SYSTEM, _CONTENT_USER),
    PromptSpec("social_post", "social_post_v3", CONTENT_SYSTEM, _CONTENT_USER),
    PromptSpec("video_copy", "video_copy_v5", CONTENT_SYSTEM, _CONTENT_USER),
    PromptSpec("claim_repair", "claim_repair_v2", REPAIR_SYSTEM, _REPAIR_USER),
    PromptSpec("claim_sources", "claim_sources_v1", _CLAIM_SOURCES_SYSTEM, _CLAIM_SOURCES_USER),
    PromptSpec("claim_extract", "claim_extract_v1", _CLAIM_EXTRACT_SYSTEM, _CLAIM_EXTRACT_USER),
    PromptSpec("research_plan", "research_plan_v1", _RESEARCH_PLAN_SYSTEM, _RESEARCH_PLAN_USER),
    PromptSpec(
        "research_summary", "research_summary_v1", _RESEARCH_SUMMARY_SYSTEM, _RESEARCH_SUMMARY_USER
    ),
    # 普通网页搜索（非 AI 搜索）→ 整理成资料。和 research_summary 的区别：
    # 这里不抓网页正文，只用搜索结果里那几行标题/摘要，所以约束写得更死。
    PromptSpec("search_digest", "search_digest_v1", _SEARCH_DIGEST_SYSTEM, _SEARCH_DIGEST_USER),
    # 资料 → 事实卡：把"能逐条核对的最小事实"拆出来。quote 会被服务层回原文核验，
    # 查不到就丢卡——这是本项目"可复核"的地基。
    PromptSpec("fact_cards", "fact_cards_v1", _FACT_CARDS_SYSTEM, _FACT_CARDS_USER),
    # 事实卡 → 缺口清单：只说"照现在的事实还讲不清什么"，不猜资料里可能有什么。
    PromptSpec("fact_gaps", "fact_gaps_v1", _GAPS_SYSTEM, _GAPS_USER),
    # 已确认说法 → 连接：模型只说「这两条是什么关系」，不新增、不改写。
    PromptSpec("graph_links", "graph_links_v1", _GRAPH_SYSTEM, _GRAPH_USER),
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
        user_note: str = "",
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
            "script_block": "（本次没有附带脚本分镜，按项目资料写口播稿）",
            "errors": errors or "（未提供）",
            "user_note": (user_note.strip() or "（本次没有额外要求）"),
        }
        if extra:
            # 检索研究类模板吃的是 question / web_block 这类额外变量，
            # 统一并进来，避免给 render() 造第二套参数表。
            variables.update({k: str(v) for k, v in extra.items()})
        system = Template(spec.system).safe_substitute(variables)
        user = Template(spec.user).safe_substitute(variables)
        if content_type is ContentType.video_copy:
            # 口播稿要"对着脚本念"，所以把这一版分镜原文塞进 user 消息：
            # 不给分镜，模型只能按资料自由发挥，段数、镜号、信息点全对不上。
            user = (
                user
                + "\n\n【已生成的短视频脚本分镜（口播稿必须逐镜对应）】\n"
                + variables["script_block"]
                + "\n\n要求：段数 = 分镜数，shot_no 用上面的镜号，每段只讲这一镜里出现的东西。"
            )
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
                'structured_sections 必须是 {"shots": [{"no": 1, "timecode": "00:00-00:03", '
                '"shot_size": "近景", "visual": "…", "vo": "…", "audio": "…", '
                '"on_screen": "…", "duration_s": 3}]}；shots 8–12 个，每镜必须给全 8 个字段。\n'
                "- timecode 格式 00:00-00:03（精确到秒，与上一镜首尾相接）；\n"
                "- shot_size 只能取 远景/全景/中景/近景/特写 之一；\n"
                "- vo 用短句：单句 8–18 字（硬上限 20 字，超了会被要求拆句），一镜最多两句、"
                "合计不超过 40 字，句末带口语停顿符号；无口播的镜头给空字符串；\n"
                "- audio 精确到类型（例：轻快钢琴 + 鼓点），禁止「舒缓音乐」这类模糊词；\n"
                "- duration_s 1–5 秒（首镜与转场镜 1 秒，情绪镜 2–3 秒），全片合计 55–60。"
            )
        if content_type is ContentType.social_post:
            return 'structured_sections 必须是 {"hashtags": ["#话题1", "#话题2"]}。'
        if content_type is ContentType.video_copy:
            return (
                'structured_sections 必须是 {"segments": [{"no": 1, "speech": "…", '
                '"duration_s": 6, "shot_no": 1}]}；每段 speech 30–70 字。'
                "**段数必须等于分镜数，shot_no 逐个对应脚本镜号**，每段只讲那一镜的画面与口播里出现的信息。"
            )
        return ""


def platform_of(project: Project) -> str:
    """取第一个平台作为"主平台"，仅用于提示词提示语。"""
    items = _split_items(project.platforms)
    return items[0] if items else ""


DEFAULT_REGISTRY = PromptRegistry()

