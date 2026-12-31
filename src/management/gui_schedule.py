"""Common business clock and read-only agenda for the home, today and plan views."""
import datetime as dt
from zoneinfo import ZoneInfo
from PySide6.QtCore import QDate, QTime


def business_clock(zone=None):
    instant = dt.datetime.now(dt.timezone.utc)
    local = instant.astimezone(ZoneInfo(zone)) if zone else instant.astimezone()
    return QDate(local.year, local.month, local.day), QTime(local.hour, local.minute)


def _minute(value):
    if value == '24:00':
        return 1440
    clock = QTime.fromString(str(value), 'HH:mm')
    return clock.hour()*60 + clock.minute() if clock.isValid() else None


def agenda_groups(items, day, today, now):
    """Do not sort the source plan or turn elapsed clock time into feedback."""
    if day < today:
        return []
    minute = now.hour()*60+now.minute() if day == today else -1
    current, fixed, scheduled, flexible = [], [], [], []
    for item in items:
        if (item.get('reported') or item.get('result') or item.get('target_archived')
                or item.get('available') is False):
            continue
        start, end = _minute(item.get('start')), _minute(item.get('end'))
        if start is None:
            if not item.get('fixed_schedule'):
                flexible.append(item)
        elif start <= minute:
            if (end is None and minute == start) or (end is not None and (minute < end or end < start)):
                current.append((start,item))
        else:
            (fixed if item.get('fixed_schedule') else scheduled).append((start,item))
    def earliest(group):
        if not group:
            return []
        first = min(t for t,_ in group)
        return [item for t,item in group if t == first]
    groups = [('当前时段', [item for _,item in sorted(current,key=lambda pair:pair[0])]),
              ('下一场固定安排', earliest(fixed)), ('下一项定时任务', earliest(scheduled)),
              ('可自主安排', flexible)]
    return [(label,rows) for label,rows in groups if rows]


def schedule(result, day):
    items = result.get('items', (result.get('plan') or {}).get('agenda', []))
    return agenda_groups([*items, *result.get('continuations', [])], day,
                         *business_clock(result.get('timezone')))


def describe(label, rows):
    def title(item):
        clock = item.get('start') or ''
        if clock and item.get('end'):
            clock += '–' + item['end']
        if item.get('continued'):
            clock += '（跨日）'
        return (clock + ' ' + (item.get('display_title') or item.get('title') or '计划事项')).strip()
    if label == '可自主安排':
        return title(rows[0]) + (f' 等 {len(rows)} 项' if len(rows)>1 else '')
    return '、'.join(map(title,rows))


def summary_text(groups):
    return '\n'.join(label+'  '+describe(label,rows) for label,rows in groups)
