from zoneinfo import ZoneInfo
from datetime import datetime, timezone
import locale

def local_datetime(value, format='%d.%m.%Y %H:%M:%S', tz='Europe/Moscow'):
    if not value:
        return ''

    # Если datetime naive — приводим к UTC
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    tz = ZoneInfo(tz)
    localized = value.astimezone(tz)
    return localized.strftime(format)

def format_datetime_ru(value: datetime, format="%d %B %Y"):
    try:
        locale.setlocale(locale.LC_TIME, 'ru_RU.UTF-8')  # Linux
    except:
        locale.setlocale(locale.LC_TIME, '')  # Windows/macOS

    return value.strftime(format).capitalize()