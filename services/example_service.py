"""内置示例：三条不同形态的消息（会议纪要 / 聊天记录 / 邮件）。

为什么要有示例：
- 第一次打开的人不知道该粘什么，三条样例能让他 30 秒内走完整条流程；
- 它们覆盖了三种典型写法，用来验证"提取 → 审核 → 图谱"在真实文本下是否站得住。

**全部为虚构内容**，人名、机构、地名都不指向任何真实对象；
导入时会打上 `note="演示数据（虚构）"`，导出的 Markdown 里也会注明。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.enums import Channel
from services.ingest_service import Draft

_NOTE = "演示数据（虚构）"


def _at(days_ago: int, hour: int, minute: int) -> datetime:
    now = datetime.now(timezone.utc)
    return (now - timedelta(days=days_ago)).replace(hour=hour, minute=minute, second=0, microsecond=0)


_DEMOS: tuple[Draft, ...] = (
    Draft(
        title="云水镇文旅项目推进会纪要",
        sender="项目组",
        sent_at=_at(6, 2, 30),
        channel=Channel.demo,
        note=_NOTE,
        text=(
            "云水镇文旅项目推进会纪要（2026年4月12日）\n"
            "参会：青禾文旅发展有限公司、云水镇人民政府、设计团队。\n"
            "林岚老师介绍，云水镇老街全长3.2公里，沿街有47处清末民居，"
            "其中11处已完成修缮。\n"
            "青禾文旅发展有限公司提出「慢行环线」方案：以云水镇码头为起点，"
            "串联老街、陶艺工坊和河滩营地，全程步行约90分钟。\n"
            "云水镇人民政府表示，码头停车场可在五一前增加到120个车位。\n"
            "设计团队负责《云水镇导视系统》的深化设计，5月底交第一版。"
        ),
    ),
    Draft(
        title="和博物馆周主任的聊天记录",
        sender="周明",
        sent_at=_at(3, 9, 10),
        channel=Channel.demo,
        note=_NOTE,
        text=(
            "周明主任：临江市博物馆下个月想做一场「陶与日常」特展，"
            "能不能请你们的陶艺工作室来做展陈？\n"
            "我：可以，但需要先看藏品清单。\n"
            "周明主任：清单周三发你，共86件，主要是民国时期的日用陶器。\n"
            "我：展期多久？\n"
            "周明主任：初步定在6月15日到8月20日，临江市博物馆二层临展厅。\n"
            "我：那我们这周先出一版动线草图。"
        ),
    ),
    Draft(
        title="高校研学合作邮件",
        sender="王越",
        sent_at=_at(1, 1, 5),
        channel=Channel.demo,
        note=_NOTE,
        text=(
            "主题：关于联合开发研学课程的初步想法\n"
            "你好，我是齐鲁工业大学设计学院的王越教授。\n"
            "我们学院计划在秋季学期开设一门「地方文化调研与设计」课程，"
            "希望与青禾文旅发展有限公司共建实践基地。\n"
            "初步设想是带20名学生到云水镇驻地两周，完成3套导视方案和1份调研报告。\n"
            "如果可行，我下周带两位助教来云水镇看现场。"
        ),
    ),
)


def demo_drafts() -> list[Draft]:
    """每次返回新对象，避免调用方改动污染模块级常量。"""
    return [
        Draft(
            text=draft.text,
            title=draft.title,
            sender=draft.sender,
            sent_at=draft.sent_at,
            note=draft.note,
            channel=draft.channel,
        )
        for draft in _DEMOS
    ]


def demo_count() -> int:
    return len(_DEMOS)
