"""Calendar starts for server routines, using their explicitly displayed timezone."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ZONE = ZoneInfo('Europe/Zurich')
KINDS = ('manual', 'once', 'daily', 'weekly', 'monthly', 'interval')


def validate(clock):
    keys = {'kind', 'time', 'date', 'days', 'month_day', 'minutes'}
    if not isinstance(clock, dict) or set(clock) != keys or clock['kind'] not in KINDS:
        raise ValueError('Ungültiger Zeitplan.')
    try:
        if len(clock['time']) != 5 or time.fromisoformat(clock['time']).second:
            raise ValueError()
        if date.fromisoformat(clock['date']).isoformat()!=clock['date']:raise ValueError()
    except (TypeError, ValueError):
        raise ValueError('Datum und Uhrzeit prüfen.') from None
    if not isinstance(clock['days'], list) or len(clock['days'])>7 or any(type(d) is not int or not 0 <= d <= 6 for d in clock['days']):
        raise ValueError('Ungültige Wochentage.')
    if clock['kind'] == 'weekly' and not clock['days']:
        raise ValueError('Mindestens einen Wochentag wählen.')
    if type(clock['month_day']) is not int or not 1 <= clock['month_day'] <= 31:
        raise ValueError('Tag im Monat: 1 bis 31.')
    if type(clock['minutes']) is not int or not 15 <= clock['minutes'] <= 525600:
        raise ValueError('Intervall: 15 Minuten bis ein Jahr.')
    return clock


def wall(day, at, zone=ZONE):
    local = datetime.combine(day, time.fromisoformat(at))
    candidates = []
    for fold in (0, 1):
        value = local.replace(tzinfo=zone, fold=fold)
        if value.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == local:
            candidates.append(value.timestamp())
    return min(candidates) if candidates else None


def starts(clock, now=None, count=3, zone='Europe/Zurich'):
    zone=ZoneInfo(zone)
    validate(clock)
    now = datetime.now().timestamp() if now is None else now
    kind = clock['kind']
    if kind == 'manual':
        return []
    if kind == 'interval':
        return [now + clock['minutes'] * 60 * (i + 1) for i in range(count)]
    if kind == 'once':
        value = wall(date.fromisoformat(clock['date']), clock['time'], zone)
        return [value] if value is not None and value > now else []
    today = datetime.fromtimestamp(now, zone).date()
    result = []
    for offset in range(370):
        day = today + timedelta(days=offset)
        if kind == 'weekly' and day.weekday() not in clock['days']:
            continue
        if kind == 'monthly' and day.day != clock['month_day']:
            continue
        value = wall(day, clock['time'], zone)
        if value is not None and value > now:
            result.append(value)
            if len(result) == count:
                break
    return result


def default():
    return dict(kind='weekly', time='08:00', date=date.today().isoformat(), days=[0], month_day=1, minutes=60)
