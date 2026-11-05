"""U-07：库里存 UTC，界面显示本机时区（否则差 8 小时）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.ids import local_time, to_db_time


def test_utc_时间显示成这台机器的本地时区() -> None:
    utc = datetime(2026, 11, 5, 2, 0, tzinfo=timezone.utc)

    shown = local_time(utc)

    assert shown.utcoffset() == datetime.now().astimezone().utcoffset()
    assert shown.timestamp() == utc.timestamp()


def test_没有时区的旧数据按_utc_解释再转本地() -> None:
    naive = datetime(2026, 11, 5, 2, 0)

    shown = local_time(naive)

    as_utc = naive.replace(tzinfo=timezone.utc)
    assert shown.timestamp() == as_utc.timestamp()


def test_库里存的仍是_utc_文本不受显示影响() -> None:
    utc = datetime(2026, 11, 5, 2, 0, tzinfo=timezone.utc)

    assert to_db_time(utc).startswith("2026-11-05T02:00")
