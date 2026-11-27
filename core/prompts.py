"""提示词模块与注册表。

只有一件事交给模型：**从一条消息里抽出实体和它们之间的关系**。
所以这里只有两个模版——抽取、修复重试。

三条铁律写在代码里，而不是只写在文档里：

1. 模板里**不允许**出现 `review_status` / `approved` / `reviewer_note`，
   渲染后还要再断言一次——模型没有审核权，不给它这个字段名，它就不会去编。
2. 版本号跟着模版走：语义一变就 +1，并把 `prompt_sha256` 落进 `extraction`，
   这样"这批实体是哪个版本的提示词抽出来的"永远答得出来。
3. 抽取口径与界面口径共用 `core.enums` 的中文标签，不各写一份，
   否则模型写"机构"、程序认"组织"，实体类型会莫名其妙全落到"其他"。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from string import Template

from core.enums import ENTITY_LABEL, RELATION_LABEL

Message = dict[str, str]

# 出现在渲染结果里就说明提示词把审核权交给了模型
FORBIDDEN_TERMS: tuple[str, ...] = (
    "review_status",
    "human_confirmed",
    "reviewer_note",
)

# 一条消息最多喂给模型这么多字：再长就切成两条消息。
MESSAGE_TEXT_LIMIT = 6000
MAX_ENTITIES = 30
MAX_RELATIONS = 40

_ENTITY_TYPE_LIST = "、".join(label for label in ENTITY_LABEL.values())
_RELATION_TYPE_LIST = "、".join(label for label in RELATION_LABEL.values())

EXTRACT_SYSTEM = f"""你是一个信息抽取器。输入是一段中文消息（聊天记录、邮件、会议纪要或笔记），
你要从中抽出**实体**以及实体之间的**关系**，输出一个 JSON 对象。

【实体】
- 实体是这段消息里被提到的、可以单独指认的东西：人物、组织、地点、事件、概念、物品、时间、数量。
- **数量与时间要克制**：只抽有明确业务含义的（金额、工期、名额、容量、截止日期）；
  「第3条」「10分钟」这类只在描述动作时出现的数字、以及纯日期碎片，不要抽成独立实体。
  判断标准：如果这个数字/时间单独拿出来没有任何意义，就不要给它一行。
- **数量与时间要克制**：只抽有明确业务含义的（金额、工期、名额、容量、截止日期）；
  「第3条」「10分钟」这类只在描述动作时出现的数字、以及纯日期碎片，不要抽成独立实体。
  判断标准：如果这个数字/时间单独拿出来没有任何意义，就不要给它一行。
- type 只能取：{_ENTITY_TYPE_LIST}。
- name 用原文里的写法，不要改写、不要加书名号或引号；同一个东西只出现一次，别的写法放进 aliases。
- description 一句话说清"它在这段消息里是什么"，不超过 60 字，只能使用原文信息。
- evidence 必须是**原文里连续的一段话**（10–60 字），用来让人核对。要求：
  · 一字不改，包括「（」「）」这类标点；
  · 不允许省略中间的字，也不允许用「…」「...」「等等」把两处拼起来；
  · 程序会去掉空白与标点后逐字比对，拼出来的引文会被判为无效；
  · 一句话太长就截取其中连续的一小段；找不到原文依据就不要给这条实体。
- confidence 是你对"这确实是一个独立实体"的把握，0 到 1 之间的小数。

【关系】
- source 和 target 必须与上面 entities 里某个 name **逐字相同**（不要用简称、不要加书名号或引号）。
  想用别名，就先把别名写进对应实体的 aliases 里；对不上的关系会被程序直接丢弃。
- type 只能取：{_RELATION_TYPE_LIST}。
- 只抽原文明确表达的关系。两样东西只是"在同一段话里出现"不算关系。
- description 一句话说明这个关系在原文里是怎么说的；evidence 同样必须是原文逐字片段。

【硬约束】
1. 只使用这段消息里的信息。不许补充常识、不许推断背景、不许写"据了解"。
2. 不要输出 id、序号、时间戳，也不要输出任何"是否已核实 / 审核状态"之类的字段。
3. 宁可少抽，也不要编。消息里没有可抽的结构化信息时，entities 和 relations 都给空数组。
4. 只输出一个 JSON 对象，不要 Markdown 代码块，不要解释文字。

输出格式：
{{"summary": "一句话概括这段消息在讲什么",
  "entities": [{{"name": "…", "type": "…", "description": "…", "aliases": ["…"], "evidence": "…", "confidence": 0.8}}],
  "relations": [{{"source": "…", "target": "…", "type": "…", "description": "…", "evidence": "…", "confidence": 0.7}}]}}"""

EXTRACT_USER = """消息标题：$title
来源渠道：$channel_label
发送者：$sender
时间：$sent_at

消息原文：
<<<
$message_text
>>>

补充要求：$focus

请按约定输出 JSON。最多 $max_entities 个实体、$max_relations 条关系。"""

REPAIR_SYSTEM = """你上一条输出没有通过程序校验。请**只修正被指出的问题**，
其余已经正确的实体与关系原样保留，重新输出一个完整的 JSON 对象。

规则不变：
1. 只使用消息原文里的信息，evidence 必须是原文逐字片段；
2. 关系两端必须是 entities 里出现过的 name；
3. 不要输出审核状态、id、序号；
4. 只输出 JSON，不要解释文字，不要 Markdown 代码块。"""

REPAIR_USER = """$errors

请重新输出完整的 JSON。"""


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


_SPECS: tuple[PromptSpec, ...] = (
    PromptSpec("extract", "extract-v1", EXTRACT_SYSTEM, EXTRACT_USER),
    PromptSpec("extract_repair", "extract-repair-v1", REPAIR_SYSTEM, REPAIR_USER),
)

# 模块 → 流程阶段（写进 extraction / 日志，便于复盘"哪一步出的问题"）
STAGE_BY_MODULE: dict[str, str] = {"extract": "extract", "extract_repair": "extract"}


class PromptRegistry:
    """模块 → 模版。`render()` 出去的消息已经过禁词断言。"""

    def __init__(self, specs: tuple[PromptSpec, ...] = _SPECS) -> None:
        self._specs = {spec.module: spec for spec in specs}

    def modules(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def spec(self, module: str) -> PromptSpec:
        try:
            return self._specs[module]
        except KeyError as exc:
            raise KeyError(
                f"未注册的提示词模块：{module}（可用：{'、'.join(self._specs)}）"
            ) from exc

    def version(self, module: str) -> str:
        return self.spec(module).version

    def fingerprint(self, module: str) -> str:
        return self.spec(module).fingerprint

    def render(self, module: str, *, extra: dict[str, str] | None = None) -> list[Message]:
        spec = self.spec(module)
        variables = {
            "title": "（未命名消息）",
            "channel_label": "粘贴",
            "sender": "（未提供）",
            "sent_at": "（未提供）",
            "message_text": "",
            "focus": "（本次没有额外要求）",
            "max_entities": str(MAX_ENTITIES),
            "max_relations": str(MAX_RELATIONS),
        }
        if extra:
            variables.update({key: str(value) for key, value in extra.items()})
        variables["message_text"] = variables["message_text"][:MESSAGE_TEXT_LIMIT]
        system = Template(spec.system).safe_substitute(variables)
        user = Template(spec.user).safe_substitute(variables)

        rendered = f"{system}\n{user}"
        for term in FORBIDDEN_TERMS:
            if term in rendered:
                raise AssertionError(
                    f"提示词 {spec.version} 渲染出了 {term!r}：审核结论不由模型产出"
                )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def render_repair(self, *, errors: str) -> list[Message]:
        spec = self.spec("extract_repair")
        variables = {"errors": errors}
        return [
            {"role": "system", "content": Template(spec.system).safe_substitute(variables)},
            {"role": "user", "content": Template(spec.user).safe_substitute(variables)},
        ]


DEFAULT_REGISTRY = PromptRegistry()
