"""Pure typed conditions for versioned Code plans."""
import json
import math


FIELDS = {
    'item': ('Aktuelle Textzeile', 'text'), 'item_index': ('Elementnummer', 'number'),
    'text': ('Text', 'text'), 'filename': ('Dateiname', 'text'),
    'extension': ('Dateityp', 'text'), 'size': ('Dateigröße in Bytes', 'number'),
    'sender': ('Absender', 'text'), 'recipient': ('Empfänger', 'text'), 'attachment_names': ('Anhangname', 'text'), 'subject': ('Betreff', 'text'),
    'has_attachment': ('Anhang vorhanden', 'boolean'),
    'project_id': ('Projektkennung', 'text'), 'project_status': ('Projektstatus', 'text'),
    'weekday': ('Wochentag (0 = Montag)', 'number'), 'hour': ('Stunde', 'number'),
    'result': ('Ergebnistext', 'text'), 'matched': ('KI-Prüfung trifft zu', 'boolean'),
    'success': ('Vorheriger Schritt erfolgreich', 'boolean'),
}
OPERATORS = {
    'text': ('contains', 'equals', 'starts_with', 'ends_with', 'exists'),
    'number': ('equals', 'greater', 'less', 'at_least', 'at_most', 'exists'),
    'boolean': ('equals', 'exists'),
}


def validate(value, available=None, depth=0):
    if depth > 4 or not isinstance(value, dict):
        raise ValueError('Bedingung ist zu tief verschachtelt oder ungültig.')
    if set(value) == {'all'} or set(value) == {'any'}:
        rows = next(iter(value.values()))
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            raise ValueError('Eine bis acht Bedingungen je Gruppe wählen.')
        for row in rows:
            validate(row, available, depth + 1)
    elif set(value) == {'not'}:
        validate(value['not'], available, depth + 1)
    elif set(value) == {'field', 'op', 'value'}:
        key, op, expected = value['field'], value['op'], value['value']
        if not isinstance(key, str) or key not in FIELDS or available is not None and key not in available:
            raise ValueError('Dieses Feld ist an dieser Stelle nicht verfügbar.')
        kind = FIELDS[key][1]
        if not isinstance(op, str) or op not in OPERATORS[kind]:
            raise ValueError('Unpassender Vergleich.')
        if op == 'exists':
            if type(expected) is not bool:
                raise ValueError('Vorhandensein als Ja/Nein angeben.')
        elif kind == 'number':
            if type(expected) not in (int, float) or type(expected) is float and not math.isfinite(expected):
                raise ValueError('Eine endliche Zahl eingeben.')
        elif kind == 'boolean':
            if type(expected) is not bool:
                raise ValueError('Ja oder Nein wählen.')
        elif not isinstance(expected, str) or len(expected) > 2000 or '\0' in expected:
            raise ValueError('Vergleichstext mit höchstens 2.000 Zeichen eingeben.')
    else:
        raise ValueError('Ungültige Bedingungsfelder.')
    if len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 12000:
        raise ValueError('Bedingung ist zu groß.')
    return value


def evaluate(value, data):
    validate(value)
    if 'all' in value:
        return all(evaluate(row, data) for row in value['all'])
    if 'any' in value:
        return any(evaluate(row, data) for row in value['any'])
    if 'not' in value:
        return not evaluate(value['not'], data)
    key, op, expected = value['field'], value['op'], value['value']
    actual = data.get(key)
    if op == 'exists':
        return (actual is not None and actual != '') == expected
    if actual is None:
        return False
    kind = FIELDS[key][1]
    if kind == 'boolean':
        return type(actual) is bool and actual == expected
    if kind == 'number':
        if type(actual) not in (int, float) or type(actual) is float and not math.isfinite(actual):
            return False
        return {'equals': lambda: actual == expected, 'greater': lambda: actual > expected,
                'less': lambda: actual < expected, 'at_least': lambda: actual >= expected,
                'at_most': lambda: actual <= expected}[op]()
    if not isinstance(actual, str):
        return False
    actual, expected = actual.casefold(), expected.casefold()
    return {'equals': lambda: actual == expected, 'contains': lambda: expected in actual,
            'starts_with': lambda: actual.startswith(expected), 'ends_with': lambda: actual.endswith(expected)}[op]()
