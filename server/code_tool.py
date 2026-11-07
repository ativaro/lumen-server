"""Structured tool rules, with lossless editing of existing free-form tools."""
import json

def spec(text):
    try: value = json.loads(text)
    except (TypeError, ValueError): raise ValueError('Ungültige Werkzeugregeln.') from None
    if not isinstance(value, dict) or set(value) != {'input', 'output', 'rules'}:
        raise ValueError('Ungültige Werkzeugregeln.')
    if any(not isinstance(value[key], str) or '\0' in value[key] for key in ('input', 'output')):
        raise ValueError('Ein- und Ausgabe prüfen.')
    if not isinstance(value['rules'], list) or not value['rules']:
        raise ValueError('Mindestens eine Regel ist erforderlich.')
    if any(not isinstance(r, str) or not r.strip() or len(r) > 20000 or '\0' in r for r in value['rules']):
        raise ValueError('Bitte alle Regeln vollständig eintragen.')
    return value


def instructions(value):
    value = spec(json.dumps(value))
    return ('Eingabe: '+value['input']+'\n\n' if value['input'].strip() else '') + '\n'.join(f'{i+1}. {rule}' for i, rule in enumerate(value['rules'])) + ('\n\nErgebnis: '+value['output'] if value['output'].strip() else '')


def editing(item):
    text = item['definition'].get('tool_spec')
    return spec(text) if text else dict(input='', output='', rules=[item['definition'].get('prompt', '')])
