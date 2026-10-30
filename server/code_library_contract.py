"""Portable definitions for the native and server Code & Automation collection."""
import json
import re
from uuid import UUID

KINDS = ('app', 'tool', 'automation', 'code')
LIMITS = {'prompt': 20000, 'workflow_id': 80,
          'routine_id': 80, 'source_task': 80, 'draft_prompt':20000, 'flow':30000, 'tool_spec':20000, 'editor':20,
          'assistant_policy':20, 'code_entry':36, 'code_revision':10, 'code_sha256':64, 'runtime':6}
TEMPLATE_FORMAT = 'lumen-tool/1'


def definition(kind, title, description='', value=None):
    if kind not in KINDS:
        raise ValueError('Unbekannte Eintragsart.')
    if not isinstance(title, str) or not title.strip() or len(title) > 160 or '\x00' in title:
        raise ValueError('Ein Name mit höchstens 160 Zeichen ist erforderlich.')
    if not isinstance(description, str) or len(description) > 2000 or '\x00' in description:
        raise ValueError('Beschreibung: höchstens 2000 Zeichen.')
    value = {} if value is None else value
    if not isinstance(value, dict) or not set(value) <= LIMITS.keys():
        raise ValueError('Ungültige Werkzeugdefinition.')
    for key, text in value.items():
        unbounded = kind == 'code' and key in ('prompt', 'draft_prompt')
        if not isinstance(text, str) or not unbounded and len(text) > LIMITS[key] or '\x00' in text:
            raise ValueError('Ungültiges Definitionsfeld: ' + key)
    origin = {'code_entry', 'code_revision', 'code_sha256'} & value.keys()
    if kind=='app' and (value.get('runtime')!='native' or not origin) or kind!='app' and 'runtime' in value:
        raise ValueError('Eine native App benötigt ihre vollständige Projektquelle.')
    if origin:
        if kind != 'app' or origin != {'code_entry', 'code_revision', 'code_sha256'}:
            raise ValueError('Eine App-Quellenangabe muss vollständig sein.')
        UUID(value['code_entry'])
        if not re.fullmatch('[1-9][0-9]{0,9}', value['code_revision']) or not re.fullmatch('[a-f0-9]{64}', value['code_sha256']):
            raise ValueError('Ungültige App-Quellenfassung.')
    if value.get('tool_spec'):
        if kind!='tool':raise ValueError('Werkzeugregeln gehören zu einem Werkzeug.')
        from .code_tool import spec,instructions
        prompt=instructions(spec(value['tool_spec']))
        if len(prompt)>20000:raise ValueError('Werkzeugregeln sind zu lang.')
        value={**value,'prompt':prompt}
    if 'assistant_policy' in value and (kind!='automation' or value['assistant_policy'] not in ('read','inbox_tasks') or not value.get('flow')):
        raise ValueError('Ungültige Berechtigung für den Lumen-Schritt.')
    if value.get('flow'):
        if __package__:
            from .code_flow import parse
        else:
            from code_flow import parse
        if kind!='automation':raise ValueError('Abläufe gehören zu einer Automation.')
        plan=parse(value['flow'])
        if value.get('assistant_policy') and any(n['kind'] in ('save_file','save_note','create_task','project_note','mail_action') for n in plan.get('nodes',[])):
            raise ValueError('Diese Berechtigung erlaubt nur Lumen-Vorschläge oder persönliche Inbox-Aufgaben; andere Schreibaktionen entfernen.')
        if value.get('editor')=='routine' and (plan.get('version')!=3 or any(n['kind'] in ('choose','condition','for_each') for n in plan['nodes'])):
            raise ValueError('Eine Routine verwendet feste Schritte. Für Bedingungen und Verzweigungen Automation wählen.')
    if 'editor' in value and (value['editor']!='routine' or kind!='automation' or not value.get('flow')):
        raise ValueError('Ungültiger Ablaufeditor.')
    if kind != 'automation' and (value.get('workflow_id') or value.get('routine_id')):
        raise ValueError('Zeitpläne gehören zu einer Automation.')
    if kind != 'code' and value.get('draft_prompt'):
        raise ValueError('Coding-Gespräche gehören zu einem Code-Projekt.')
    return {'kind': kind, 'title': title.strip(), 'description': description.strip(), 'definition': dict(value)}


def export_template(item):
    if item['kind']=='app':raise ValueError('Vollständige Apps werden über das Code-Projekt exportiert.')
    # Local paths, identity references, grants and run history never travel with a template.
    portable = {key: value for key, value in item['definition'].items() if key=='prompt'}
    if item['definition'].get('flow'):
        if __package__:
            from .code_flow import parse,prompt
        else:
            from code_flow import parse,prompt
        portable['prompt']=prompt(parse(item['definition']['flow']))
    return {'format': TEMPLATE_FORMAT, **definition(item['kind'], item['title'], item['description'], portable)}


def import_template(value):
    if isinstance(value, str):
        if len(value.encode('utf-8')) > 2000000:
            raise ValueError('Vorlage ist zu groß.')
        value = json.loads(value)
    if not isinstance(value, dict) or set(value) != {'format', 'kind', 'title', 'description', 'definition'}:
        raise ValueError('Ungültige Lumen-Vorlage.')
    if value['format'] != TEMPLATE_FORMAT or not isinstance(value['definition'], dict):
        raise ValueError('Diese Vorlagenversion wird nicht unterstützt.')
    if not set(value['definition']) <= {'prompt'}:
        raise ValueError('Vorlagen dürfen keine persönlichen Quellen oder Freigaben enthalten.')
    return definition(value['kind'], value['title'], value['description'], value['definition'])
