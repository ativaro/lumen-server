"""Pure v3 structure, adapted from Desktop 9d6fbd8 to explicit server references.

Validation permits unbound drafts. The caller must separately check configured
sources, current permissions and the saved revision before any execution.
"""
import copy
import json
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .code_conditions import validate as condition

MAX_LOOP_ITEMS = 20
MAX_EXECUTIONS = 1000
KINDS = frozenset(('manual', 'read_file', 'if_pdf', 'ai', 'condition', 'choose',
                   'ai_check', 'for_each', 'end_each', 'delay', 'filter_text',
                   'project_note', 'approval', 'save_file', 'save_note', 'create_task', 'notify', 'mail_action', 'agent', 'tool'))
BASE_FIELDS = {'weekday', 'hour', 'success'}
SOURCE_FIELDS = {
    'text': {'text'}, 'file': {'text', 'filename', 'extension', 'size'},
    'message': {'text', 'sender', 'recipient', 'subject', 'attachment_names', 'has_attachment'},
    'calendar': {'text', 'subject'}, 'project': {'text', 'project_id', 'project_status'},
}


def config(node) -> dict:
    try:
        value = json.loads(node['config'])
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError('Ungültige Bausteineinstellung.') from None
    if not isinstance(value, dict):
        raise ValueError('Ungültige Bausteineinstellung.')
    return value


def context_ref(value):
    # Share the evolving source namespace; never infer file access from a kind.
    from .context import ContextRef as CommonContextRef
    if not isinstance(value, dict) or set(value) - set(CommonContextRef.model_fields):
        raise ValueError('Ungültige Quellenreferenz.')
    if (not isinstance(value.get('id'), str) or not isinstance(value.get('kind'), str)
            or type(value.get('revision')) is not int
            or 'mode' in value and not isinstance(value['mode'], str)):
        raise ValueError('Ungültige Quellenreferenz.')
    CommonContextRef.model_validate(value)


def project_ref(value):
    if not isinstance(value, dict) or set(value) - {'project_id', 'revision'}:
        raise ValueError('Ungültige Projektreferenz.')
    if 'project_id' in value:
        identity = value['project_id']
        if not isinstance(identity, str):
            raise ValueError('Ungültige Projektkennung.')
        if identity:
            UUID(identity)
    if 'revision' in value and (type(value['revision']) is not int or value['revision'] < 0):
        raise ValueError('Ungültige Projektfassung.')


def source(value):
    if not isinstance(value, dict) or not isinstance(value.get('kind'), str) or value['kind'] not in SOURCE_FIELDS:
        raise ValueError('Eine verfügbare Eingabequelle wählen.')
    kind = value['kind']
    fields = {'text': {'text'}, 'message': {'text', 'sender', 'recipient', 'subject', 'attachment_names', 'has_attachment'},
              'calendar': {'text', 'subject'}, 'file': {'ref'},
              'project': {'project_id', 'revision'}}[kind]
    if set(value) - fields - {'kind', 'trigger', 'blocks'}:
        raise ValueError('Unbekannte Eingabefelder.')
    if 'blocks' in value:
        from .code_content import validate as content_blocks
        content_blocks(value['blocks'])
    for key in fields & value.keys():
        item = value[key]
        if key == 'ref':
            if item is not None:
                context_ref(item)
        elif key in ('project_id', 'revision'):
            continue
        elif key == 'has_attachment':
            if type(item) is not bool:
                raise ValueError('Anhang als Ja/Nein wählen.')
        elif not isinstance(item, str) or len(item) > 8000 or '\0' in item:
            raise ValueError('Ungültige Eingabe.')
    if kind == 'project':
        project_ref({k: value[k] for k in ('project_id', 'revision') if k in value})
    if 'trigger' in value:
        trigger = value['trigger']
        if not isinstance(trigger, dict) or trigger.get('kind') not in ('clock', 'file', 'project', 'folder', 'note', 'message', 'calendar', 'service'):
            raise ValueError('Einen verfügbaren Auslöser wählen.')
        if trigger['kind'] in ('note', 'message', 'calendar', 'service'):
            from .code_event_sources import validate
            validate(trigger, kind)
        elif trigger['kind'] == 'clock':
            from .code_clock import validate as clock_validate
            if not {'kind', 'clock'} <= set(trigger) <= {'kind', 'clock', 'timezone'}:
                raise ValueError('Ungültige Auslöserfelder.')
            clock_validate(trigger['clock'])
            if 'timezone' in trigger:
                zone = trigger['timezone']
                if not isinstance(zone, str) or not 1 <= len(zone) <= 80 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in zone):
                    raise ValueError('Ungültige Zeitzone.')
                try:
                    ZoneInfo(zone)
                except (ValueError, ZoneInfoNotFoundError):
                    raise ValueError('Ungültige Zeitzone.') from None
            if trigger['clock']['kind'] == 'manual':
                raise ValueError('Für einen Zeitplan eine Wiederholung wählen.')
        elif trigger['kind'] == 'folder':
            if (not {'kind', 'folder_id', 'revision'} <= set(trigger) <= {'kind', 'folder_id', 'revision', 'event', 'recursive'} or kind != 'file'
                    or not isinstance(trigger['folder_id'], str) or type(trigger['revision']) is not int
                    or trigger['revision'] < 0):
                raise ValueError('Einen Drive-Ordner mit seiner Fassung auswählen.')
            if trigger.get('event', 'any') not in ('any', 'created', 'changed') or type(trigger.get('recursive', False)) is not bool:
                raise ValueError('Dateiereignis und Unterordner ausdrücklich wählen.')
            if trigger['folder_id']:
                UUID(trigger['folder_id'])
                if trigger['revision'] < 1:
                    raise ValueError('Einen Drive-Ordner mit seiner Fassung auswählen.')
            elif trigger['revision'] != 0:
                raise ValueError('Einen Drive-Ordner mit seiner Fassung auswählen.')
            if value.get('ref') is not None and value['ref']['kind'] != 'file':
                raise ValueError('Eine Testdatei aus dem Drive-Ordner auswählen.')
        else:
            if set(trigger) - ({'kind', 'event'} if trigger['kind'] == 'project' else {'kind'}) or kind != trigger['kind']:
                raise ValueError('Auslöser und Eingabequelle passen nicht zusammen.')
            if trigger['kind'] == 'project' and trigger.get('event', 'any') not in ('any', 'task_status', 'task_created', 'material'):
                raise ValueError('Projektänderung auswählen.')
            if kind == 'file' and value.get('ref') is not None and value['ref']['kind'] != 'file':
                raise ValueError('Für Dateiänderungen eine einzelne Drive-Datei wählen.')
    return value


def available(nodes, index) -> set[str]:
    fields = set(BASE_FIELDS)
    for position, node in enumerate(nodes[:index]):
        if node['kind'] == 'manual':
            fields |= SOURCE_FIELDS[source(config(node))['kind']]
        if node['kind'] == 'read_file':
            fields |= SOURCE_FIELDS['file']
        if node['kind'] in ('ai', 'ai_check', 'agent', 'tool'):
            fields |= {'text', 'result'}
        if node['kind'] == 'ai_check':
            fields.add('matched')
        if node['kind'] == 'for_each':
            end = next((i for i, other in enumerate(nodes) if other['id'] == config(node).get('end')), -1)
            if position < index < end:
                fields |= {'item', 'item_index'}
    return fields


def choose_config(node):
    value = config(node)
    if set(value) != {'cases', 'otherwise'} or not isinstance(value['cases'], list) or not 1 <= len(value['cases']) <= 12:
        raise ValueError('Eine bis zwölf Möglichkeiten je Verzweigung wählen.')
    if not isinstance(value['otherwise'], list):
        raise ValueError('Ungültiger Sonst-Weg.')
    for case in value['cases']:
        if not isinstance(case, dict) or set(case) != {'when', 'nodes'} or not isinstance(case['nodes'], list):
            raise ValueError('Ungültiger Weg.')
        condition(case['when'])
    return value


def tree(plan):
    nodes = {n['id']: copy.deepcopy(n) for n in plan['nodes']}
    owned, ends = set(), set()
    for node in nodes.values():
        if node['kind'] == 'for_each':
            value = config(node)
            if set(value) != {'nodes', 'end'} or not isinstance(value['nodes'], list) or not isinstance(value['end'], str):
                raise ValueError('Ungültige Wiederholung.')
            for identity in value['nodes'] + [value['end']]:
                if not isinstance(identity, str) or identity not in nodes or identity in owned:
                    raise ValueError('Ungültige Wiederholungszuordnung.')
                owned.add(identity)
            ends.add(value['end'])
        if node['kind'] == 'choose':
            value = choose_config(node)
            for identities in [*[case['nodes'] for case in value['cases']], value['otherwise']]:
                for identity in identities:
                    if not isinstance(identity, str) or identity not in nodes or identity in owned:
                        raise ValueError('Ein Baustein gehört zu mehreren oder unbekannten Wegen.')
                    owned.add(identity)
    if any(n['kind'] == 'end_each' and n['id'] not in ends for n in nodes.values()):
        raise ValueError('Ungültiger Schleifenabschluss.')
    visited = set()

    def expand(node, depth=0):
        if node['id'] in visited or depth > 3:
            raise ValueError('Zyklische oder zu tiefe Verzweigung.')
        visited.add(node['id'])
        if node['kind'] == 'for_each':
            value = config(node); end = nodes[value['end']]
            if end['kind'] != 'end_each' or end['config'] != node['id'] or end['id'] in visited:
                raise ValueError('Ungültiger Schleifenabschluss.')
            node['steps'] = [expand(nodes[i], depth + 1) for i in value['nodes']]
            node['end'] = end; visited.add(end['id'])
        if node['kind'] == 'choose':
            value = choose_config(node)
            node['cases'] = [{'when': case['when'], 'steps': [expand(nodes[i], depth + 1) for i in case['nodes']]} for case in value['cases']]
            node['otherwise'] = [expand(nodes[i], depth + 1) for i in value['otherwise']]
        return node

    result = [expand(node) for node in nodes.values() if node['id'] not in owned]
    if len(visited) != len(nodes):
        raise ValueError('Nicht erreichbarer oder zyklischer Weg.')
    return result


def flatten(items):
    result = []

    def append(node):
        row = {k: copy.deepcopy(node[k]) for k in ('id', 'kind', 'title', 'config')}
        if node['kind'] == 'choose':
            row['config'] = json.dumps({'cases': [{'when': case['when'], 'nodes': [step['id'] for step in case['steps']]} for case in node['cases']], 'otherwise': [step['id'] for step in node['otherwise']]}, ensure_ascii=False, separators=(',', ':'))
        if node['kind'] == 'for_each':
            row['config'] = json.dumps({'nodes': [step['id'] for step in node['steps']], 'end': node['end']['id']}, ensure_ascii=False, separators=(',', ':'))
        result.append(row)
        if node['kind'] == 'for_each':
            for child in node['steps']:
                append(child)
            result.append(copy.deepcopy(node['end']))
        if node['kind'] == 'choose':
            for case in node['cases']:
                for step in case['steps']:
                    append(step)
            for step in node['otherwise']:
                append(step)
    for node in items:
        append(node)
    return {'version': 3, 'nodes': result}


def _shape(plan, minimum, maximum):
    if not isinstance(plan, dict) or set(plan) != {'version', 'nodes'} or type(plan['version']) is not int or plan['version'] != 3:
        raise ValueError('Ungültige Bausteinversion.')
    nodes = plan['nodes']
    if not isinstance(nodes, list) or not minimum <= len(nodes) <= maximum:
        raise ValueError('Zwei bis sechzig Bausteine wählen.')
    identities = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict) or set(node) != {'id', 'kind', 'title', 'config'} or not isinstance(node['kind'], str) or node['kind'] not in KINDS:
            raise ValueError('Ungültiger Baustein.')
        for key, limit in [('id', 32), ('title', 160), ('config', 12000)]:
            if not isinstance(node[key], str) or len(node[key]) > limit or '\0' in node[key]:
                raise ValueError('Ungültiges Bausteinfeld.')
        if len(node['id']) != 32 or any(c not in '0123456789abcdef' for c in node['id']) or node['id'] in identities or not node['title'].strip():
            raise ValueError('Ungültige Bausteinkennung oder Name.')
        identities.add(node['id'])
        if (index == 0) != (node['kind'] == 'manual'):
            raise ValueError('Der erste und einzige Start ist manuell.')
    if len(json.dumps(plan, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 30000:
        raise ValueError('Ablauf ist zu groß.')
    return nodes


def validate_empty_draft(value: dict) -> dict:
    """Only for a temporary UI draft; never use this for persisted plans."""
    nodes = _shape(value, 1, 1)
    source(config(nodes[0]))
    return copy.deepcopy(value)


def validate(value: dict) -> dict:
    nodes = _shape(value, 2, 60)
    for index, node in enumerate(nodes):
        kind = node['kind']
        if kind == 'manual':
            source(config(node))
        elif kind == 'mail_action':
            from .code_mail import validate as mail_action
            mail_action(config(node))
            if source(config(nodes[0])).get('trigger',{}).get('kind')!='message':raise ValueError('Mailaktionen brauchen eine eingehende Mail als Quelle.')
        elif kind == 'tool' and node['config']:
            ref=config(node)
            if set(ref)!={'id','revision'} or type(ref['revision']) is not int or ref['revision']<1:raise ValueError('Werkzeugfassung fehlt.')
            UUID(ref['id'])
        elif kind == 'read_file' and node['config']:
            context_ref(config(node))
        elif kind == 'project_note' and node['config']:
            project_ref(config(node))
        elif kind == 'save_file' and node['config']:
            from .files import FolderName
            if any(ord(char) < 32 for char in node['config']):
                raise ValueError('Ungültiger Dateiname.')
            FolderName(name=node['config'])
        elif kind == 'delay' and (not node['config'].isdigit() or not 0 <= int(node['config']) <= 3600):
            raise ValueError('Wartezeit: null bis 3.600 Sekunden.')
        elif kind == 'condition':
            condition(config(node), available(nodes, index))
        elif kind == 'choose':
            for case in choose_config(node)['cases']:
                condition(case['when'], available(nodes, index))
    # Graph order is exact; JSON spelling of control configs is language-specific.
    def comparable(node):
        return {**node, 'config': config(node)} if node['kind'] in ('choose', 'for_each') else node

    if [comparable(n) for n in flatten(tree(value))['nodes']] != [comparable(n) for n in nodes]:
        raise ValueError('Die Reihenfolge der Wege passt nicht zum Ablauf.')
    return copy.deepcopy(value)
