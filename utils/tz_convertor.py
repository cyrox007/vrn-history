from zoneinfo import ZoneInfo

def local_datetime(value, format='%d.%m.%Y %H:%M:%S', tz='Europe/Moscow'):
    if not value:
        return ''
    tz = ZoneInfo(tz)
    localized = value.astimezone(tz)
    return localized.strftime(format)