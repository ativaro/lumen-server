"""Editable plans from the same catalog embedded in the native Inbox."""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

_DATA = json.loads(Path(__file__).with_name('inbox_templates.json').read_text())
CATALOG = _DATA['rules']
TASK_CATALOG = _DATA['tasks']


def template(identity, mode='suggest'):
    item = next((item for item in CATALOG + TASK_CATALOG if item['id'] == identity), None)
    if not item or mode not in item['modes']:
        raise HTTPException(422, 'Verfügbare Vorlage und Berechtigung wählen.')
    result = deepcopy(_DATA['templates'][identity])
    result['policy'] = 'inbox_tasks' if mode == 'tasks' else 'read'
    for node in result['plan']['nodes']:
        node['id'] = uuid4().hex
    source = json.loads(result['plan']['nodes'][0]['config'])
    if source.get('trigger', {}).get('kind') == 'clock':
        source['trigger']['clock']['date'] = date.today().isoformat()
        result['plan']['nodes'][0]['config'] = json.dumps(source, ensure_ascii=False)
    return result
