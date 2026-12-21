"""导出前脱敏：把甲方最怕外流的那几类字段换成占位符，并留一份反查表。

为什么是「导出前」而不是「录入时」
----------------------------------
资料本身要能被人读懂（否则审核无从下手），所以库里存原文、界面显示原文；
真正离开这台机器的只有导出文件。脱敏放在导出这一步，既不改动已有数据，
也不会让审核时看不到手机号而误判。

为什么占位符带序号
------------------
`〔电话1〕` 这种形式有两个好处：同一份文档里同一个号码始终是同一个编号，
读者能看出「这两处说的是同一个人」，而反查表 `映射表.txt` 只落在本机、
和导出文件放同一目录，甲方要复核就翻它。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "Redaction",
    "placeholder_terms",
    "redact",
    "redact_mapping_text",
    "restore",
]

# 顺序有意义：先吃长串（身份证含 18 位数字），再吃手机号/卡号，最后才是邮箱/域名/IP。
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("身份证", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("卡号", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("IP", re.compile(r"(?<!\d)(?:25[0-5]|2[0-4]\d|1?\d?\d)(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}(?!\d)")),
    ("证件号", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,3}\d{6,12}(?![A-Za-z0-9])")),
)

# 这些不该被当成「敏感值」替换掉：版本号、时间码、尺寸、单价这类业务数字很常见，
# 误伤会把正文改得读不懂。只在明确命中上面几种形状时才动手。


@dataclass(frozen=True, slots=True)
class Redaction:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.mapping)

    @property
    def count(self) -> int:
        return len(self.mapping)


def redact(text: str, *, extra: tuple[str, ...] | list[str] = ()) -> Redaction:
    """把敏感串换成 〔类型N〕，返回替换后文本与反查表。"""
    mapping: dict[str, str] = {}
    seen: dict[tuple[str, str], str] = {}
    out = text or ""

    def _sub(kind: str, value: str) -> str:
        key = (kind, value)
        if key in seen:
            return seen[key]
        index = sum(1 for k, _ in seen if k == kind) + 1
        token = f"〔{kind}{index}〕"
        seen[key] = token
        mapping[token] = value
        return token

    for kind, pattern in _PATTERNS:
        def _repl(match: re.Match[str], kind: str = kind) -> str:
            return _sub(kind, match.group(0))

        out = pattern.sub(_repl, out)

    for term in extra:
        raw = (term or "").strip()
        if len(raw) < 2:
            continue
        token = _sub("词", raw)
        out = out.replace(raw, token)

    return Redaction(text=out, mapping=mapping)


def restore(text: str, mapping: dict[str, str]) -> str:
    """把占位符换回原值（只在本机用，例如甲方要复核时）。

    按占位符从长到短替换：〔手机号1〕 是 〔手机号10〕 的前缀，
    先换短的会把 〔手机号10〕 拆成"原值 + 0"，同一个文件里的联系人直接串行。
    """
    out = text or ""
    for token in sorted(mapping, key=len, reverse=True):
        out = out.replace(token, mapping[token])
    return out


def redact_mapping_text(mapping: dict[str, str]) -> str:
    """反查表的可读形式：占位符 → 原值，带一句来源说明。"""
    if not mapping:
        return "本次导出没有需要脱敏的字段。\n"
    lines = [
        "CreatorFlow 导出脱敏 · 反查表",
        "",
        "本文件与导出正文配套使用：正文里的占位符在这里能查到原值。",
        "它和正文放在同一目录，同样不要外发。",
        "",
    ]
    lines += [f"{token}\t{value}" for token, value in sorted(mapping.items())]
    return "\n".join(lines) + "\n"


def placeholder_terms(text: str) -> tuple[str, ...]:
    """取出文本里出现过的占位符（给测试和界面做校验用）。"""
    return tuple(sorted(set(re.findall(r"〔[^〕]{1,12}〕", text or ""))))
