"""最小 5 字段 cron 解析与下一次触发时间计算（UTC，无第三方依赖）。

字段顺序：``分 时 日 月 周``。支持 ``*``、``*/n``、``a-b``、``a-b/n``、
逗号列表、月份英文缩写（JAN-DEC）与星期英文缩写（SUN-SAT）；星期 0/7
都表示周日。日与周同时受限时按标准 cron 语义取并集（任一匹配即可）。

不支持 ``L`` / ``W`` / ``#`` / 宏（``@daily``）等扩展语法，解析时直接报错。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

_MONTH_NAMES = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_DOW_NAMES = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}


class CronError(ValueError):
    """cron 表达式语法非法或没有可预期的触发时间。"""


def _parse_value(token: str, lo: int, hi: int, names: dict[str, int] | None) -> int:
    raw = token.strip()
    if not raw:
        raise CronError("cron 字段包含空值")
    lowered = raw.lower()
    if names is not None and lowered in names:
        value = names[lowered]
    else:
        if not raw.isdigit():
            raise CronError(f"cron 字段取值不合法：{raw!r}")
        value = int(raw)
    if value < lo or value > hi:
        raise CronError(f"cron 字段取值超出范围 {lo}-{hi}：{raw!r}")
    return value


def _parse_field(
    raw: str,
    lo: int,
    hi: int,
    *,
    names: dict[str, int] | None = None,
    wrap_weekday: bool = False,
) -> frozenset[int]:
    text = raw.strip()
    if not text:
        raise CronError("cron 字段不能为空")
    values: set[int] = set()
    for part in text.split(","):
        item = part.strip()
        if not item:
            raise CronError(f"cron 字段包含空项：{raw!r}")
        if item.count("/") > 1:
            raise CronError(f"cron 步长语法非法：{item!r}")
        base = item
        step = 1
        if "/" in item:
            base, step_text = item.split("/", 1)
            if not step_text.strip().isdigit():
                raise CronError(f"cron 步长必须是正整数：{item!r}")
            step = int(step_text)
            if step <= 0:
                raise CronError(f"cron 步长必须大于 0：{item!r}")
        if base == "*":
            start, end = lo, hi
            range_step = step
        elif "-" in base:
            pieces = base.split("-")
            if len(pieces) != 2:
                raise CronError(f"cron 范围语法非法：{item!r}")
            start = _parse_value(pieces[0], lo, hi, names)
            end = _parse_value(pieces[1], lo, hi, names)
            if start > end:
                raise CronError(f"cron 范围起点不能大于终点：{item!r}")
            range_step = step
        else:
            start = _parse_value(base, lo, hi, names)
            # a/n 表示从 a 开始到上界、步长为 n；无步长时只取单值。
            end = hi if "/" in item else start
            range_step = step
        for value in range(start, end + 1, range_step):
            values.add(0 if wrap_weekday and value == 7 else value)
    if not values:
        raise CronError(f"cron 字段没有有效取值：{raw!r}")
    if wrap_weekday:
        values = {value % 7 for value in values}
    return frozenset(values)


@dataclass(frozen=True)
class CronExpression:
    """解析后的 5 字段 cron 表达式。"""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    @classmethod
    def parse(cls, expression: str) -> CronExpression:
        if not isinstance(expression, str):
            raise CronError("cron 表达式必须是字符串")
        normalized = " ".join(expression.strip().split())
        fields = normalized.split(" ")
        if len(fields) != 5 or not normalized:
            raise CronError("cron 表达式必须包含 5 个字段（分 时 日 月 周）")
        minute, hour, day, month, weekday = fields
        return cls(
            expression=normalized,
            minutes=_parse_field(minute, 0, 59),
            hours=_parse_field(hour, 0, 23),
            days=_parse_field(day, 1, 31),
            months=_parse_field(month, 1, 12, names=_MONTH_NAMES),
            weekdays=_parse_field(weekday, 0, 7, names=_DOW_NAMES, wrap_weekday=True),
            dom_wildcard=day.startswith("*"),
            dow_wildcard=weekday.startswith("*"),
        )

    def _day_matches(self, moment: dt.datetime) -> bool:
        day_match = moment.day in self.days
        weekday = (moment.weekday() + 1) % 7  # Python 周一=0；cron 周日=0
        dow_match = weekday in self.weekdays
        if self.dom_wildcard and self.dow_wildcard:
            return True
        if self.dom_wildcard:
            return dow_match
        if self.dow_wildcard:
            return day_match
        return day_match or dow_match

    def matches(self, moment: dt.datetime) -> bool:
        """判断某一分钟（忽略秒）是否匹配表达式。"""
        current = _to_utc(moment)
        return (
            current.month in self.months
            and self._day_matches(current)
            and current.hour in self.hours
            and current.minute in self.minutes
        )

    def next_after(self, after: dt.datetime) -> dt.datetime:
        """返回严格晚于 ``after`` 的下一次触发时间（UTC，秒/微秒为 0）。"""
        current = _to_utc(after).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        last_year = current.year + 12
        while current.year <= last_year:
            if current.month not in self.months:
                if current.month == 12:
                    current = current.replace(
                        year=current.year + 1, month=1, day=1, hour=0, minute=0
                    )
                else:
                    current = current.replace(month=current.month + 1, day=1, hour=0, minute=0)
                continue
            if not self._day_matches(current):
                current = (current + dt.timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if current.hour not in self.hours:
                current = (current + dt.timedelta(hours=1)).replace(minute=0)
                continue
            if current.minute not in self.minutes:
                current += dt.timedelta(minutes=1)
                continue
            return current
        raise CronError("cron 表达式在可预期范围内没有触发时间")


def _to_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def parse_cron(expression: str) -> CronExpression:
    """解析并校验语法；语义不可达（如 2 月 31 日）在计算时抛 CronError。"""
    return CronExpression.parse(expression)


def next_run_at(expression: str, after: dt.datetime) -> dt.datetime:
    """计算严格晚于 ``after`` 的下一次 UTC 触发时间。"""
    return CronExpression.parse(expression).next_after(after)


__all__ = ["CronError", "CronExpression", "next_run_at", "parse_cron"]
