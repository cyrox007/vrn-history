"""Два явно выбранных пролептических календаря; только годы н. э.

Юлианский календарь: каждые четыре года високосные; григорианский
исключает столетия, не кратные 400. Никакого автоматического перехода
по стране, году или фиксированной разницы 13 дней.
"""
from datetime import date
import re


def _julian_jdn(year, month, day):
    if any(type(x) is not int for x in (year, month, day)) or not 1 <= year <= 9999 or not 1 <= month <= 12:
        raise ValueError("Недопустимая дата")
    days = (31, 29 if year % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    if not 1 <= day <= days[month-1]:
        raise ValueError("Недопустимый день юлианского календаря")
    a = (14 - month) // 12
    y, m = year + 4800 - a, month + 12*a - 3
    return day + (153*m+2)//5 + 365*y + y//4 - 32083


# 0001-01-01 Gregorian has ordinal 1 and JDN 1721426.
def to_gregorian(year, month, day, style):
    if style == "gregorian":
        return date(year, month, day)
    if style != "julian":
        raise ValueError("Календарный стиль неизвестен")
    return date.fromordinal(_julian_jdn(year, month, day) - 1721425)


def to_julian(value):
    c = value.toordinal() + 1721425 + 32082
    d = (4*c+3)//1461
    e = c - (1461*d)//4
    m = (5*e+2)//153
    result = (d-4800+m//10, m+3-12*(m//10), e-(153*m+2)//5+1)
    if not 1 <= result[0] <= 9999:
        return None
    return result


def iso_parts(parts):
    return f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}" if parts else None


def parse_calendar_day(value, style):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Введите дату в формате ГГГГ-ММ-ДД")
    return to_gregorian(*(int(part) for part in value.split("-")), style)
