"""Durable Lumen jobs drive unmodified, persistent OpenCode sessions."""
from .code_runtime_auth import token as runtime_token
import asyncio
import json
from typing import Literal
from uuid import UUID
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .context import ContextRef
from .db import connection
from .code_project_access import authorized, task_origin, materials as session_materials
from .code_runtime_client import request as runtime
from .jobs import NewTask, submit, public_task


class Turn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_revision: int = Field(ge=1)
    prompt: str = Field(min_length=1)
    mode: Literal['plan', 'build'] = 'build'
    session_id: str = Field(pattern=r'^ses_[a-zA-Z0-9]+$')
    idempotency_key: UUID
    attachments: list[ContextRef] = Field(default_factory=list)


class CodeTask(NewTask):
    prompt: str = Field(min_length=1)
    attachments: list[ContextRef] = Field(default_factory=list)


def start(identity, body, user):
    from .code_app_access import request, REVISION, source_access, device
    from .content import personal_owner
    with authorized(identity, user, revision=body.entry_revision) as (db, _), request(db, user) as principal:
        if principal.get('device_id') and REVISION not in principal:
            principal = device(db, principal)
        info = runtime(user['id'], identity, 'GET', 'engine/session/' + body.session_id)
        if info.get('parentID'):
            raise HTTPException(422,'Bitte das Hauptgespräch fortsetzen.')
        session_materials(db, identity, user, session=body.session_id)
        if user.get('device_id'):
            source_access(db, principal, [], [ref.model_dump(mode='json') for ref in body.attachments])
        key = 'code-native:' + str(identity) + ':' + str(body.idempotency_key)
        existing = db.execute('''SELECT n.* FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
            WHERE t.actor_id=lumen_uid() AND t.idempotency_key=%s''', (key,)).fetchone()
        if existing and (existing['mode'] != body.mode or existing['session_id'] != body.session_id):
            raise HTTPException(409, 'Dieser Sendevorgang wurde bereits anders verwendet.')
        if not existing and db.execute('''SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
            WHERE n.entry_id=%s AND t.state IN ('queued','running','waiting_approval') LIMIT 1''', (identity,)).fetchone():
            raise HTTPException(409, 'OpenCode arbeitet noch an deinem vorherigen Auftrag.')
        delegated = {'id': user['id'], **({'device_id': user['device_id']} if user.get('device_id') else {})}
        from .code_materials import prepare
        destination = personal_owner(user)
        snapshots = prepare(db, body.attachments, destination=destination) if not existing else None
        job = submit(CodeTask(prompt=body.prompt, attachments=body.attachments, idempotency_key=key,
                              data_owner=destination), delegated, transaction=db, snapshots=snapshots, native_code=True)
        if not existing:
            db.execute('SELECT lumen_bind_code_native_turn(%s,%s,%s,%s,%s,%s,%s)',
                (job['id'], identity, body.mode, body.session_id, user.get('device_id'),
                 principal.get(REVISION), user.get('csrf')))
            db.execute('UPDATE code_library SET last_task=%s,last_used=now() WHERE id=%s', (job['id'], identity))
        task_origin(db, job['id'])
        return public_task(job)


def completed_answer(reply):
    if reply['info'].get('finish')=='length':
        raise RuntimeError('Das Modell hat sein Antwortlimit erreicht. Der Code-Auftrag ist nicht abgeschlossen; bitte im Code-Chat fortsetzen.')
    return '\n\n'.join(part['text'] for part in reply['parts'] if part['type']=='text')


def process(task, check, progress):
    from . import engine, native_tools
    from .content import event
    with connection(task['actor_id']) as db:
        task_origin(db, task['id'])
        turn = db.execute('SELECT * FROM code_native_turns WHERE task_id=%s', (task['id'],)).fetchone()
        lineage = session_materials(db, turn['entry_id'], session=turn['session_id'])
        materials = [{'id': row['id'], 'kind': row['kind'], 'revision': row['revision'],
                      'title': row['title']} for row in task['attachments']]
    caller_check = check
    configuration = engine.load_config(task['actor_id'])

    def check():
        caller_check()
        with connection(task['actor_id']) as db:
            task_origin(db, task['id'])
            session_materials(db, turn['entry_id'], lineage=lineage)
        if engine.load_config(task['actor_id']) != configuration:
            raise RuntimeError('Die Modellanbindung wurde geändert. Bitte erneut senden.')
        if configuration.get('base_url') and not engine.provider_origin_allowed(configuration['base_url']):
            raise RuntimeError('Die Modelladresse ist nicht mehr freigegeben.')

    provider = dict(configuration)
    model = task.get('model') or configuration.get('model')
    if not model:
        raise RuntimeError('Bitte zuerst ein Modell in Lumen auswählen.')
    provider_id, model_id = model.split('/', 1)
    npm = '@ai-sdk/openai-compatible'
    if not provider.get('base_url'):
        info = runtime(task['actor_id'], turn['entry_id'], 'POST', 'model-info',
                       {'provider': provider_id, 'model': model, 'mode': turn['mode']})
        from .code_model_proxy import SDK_BASE_URLS
        npm = info['npm']
        provider['base_url'] = info['url'] or SDK_BASE_URLS.get(npm, '')
        if not provider['base_url']:
            raise RuntimeError('Bitte die Basisadresse dieser Anbieteranbindung in Lumen ergänzen.')
    if not provider['base_url'].startswith('https://'):
        raise RuntimeError('Der Modellanbieter benötigt eine freigegebene HTTPS-Verbindung.')
    bound = {**task, '_code_project': True, '_code_mode': turn['mode']}
    with native_tools.binding(bound, check, provider=provider) as native:
        url = 'http://127.0.0.1:' + str(native['port']) + '/model'
        options = {'permission': {'*': 'allow', 'external_directory': 'deny', 'lumen_*': 'allow'},
            'model': model, 'provider': {provider_id: {'npm': npm, 'options': {'baseURL': url,
                'apiKey': native['token']}, 'models': {model_id: {'name': model_id}}}},
            'mcp': {'lumen': {'type': 'remote', 'url': native['url'], 'enabled': True, 'oauth': False,
                            'headers': {'Authorization': 'Bearer ' + native['token']}}, **native['remote_mcp']},
            'agent': {'lumen-code': {'mode': 'primary', 'description': 'Lumen Code', 'prompt':
                'Build and maintain real applications using the project files and normal OpenCode tools. '
                'Work only in this private working copy. Only the user applies reviewed changes. '
                'Use explicitly delegated remote MCP tools for requested service actions. Discover actual targets and verify outcomes. '
                'If a needed service is absent, its owner can select this Code project under Settings, Service connections, Code permissions. '
                'Use the project PORT environment variable for a development server. '
                'Read explicitly selected Lumen materials with lumen_code_material_read and follow every next_offset. '
                'Use lumen_code_process_start for development servers that must survive conversation turns. '
                'Offer real output files/folders with lumen_code_result. '
                'Running apps in Lumen Desktop can offer user-generated text with window.lumen.proposeNote({title,body}) '
                'or window.lumen.proposeTask({title,body}). Listen for lumen-ready before enabling these actions. '
                'These offers appear for review in the Lumen Code window; they never save automatically. '
                'A Lumen note, task or app is only saved after the human reviews and confirms it in the Lumen UI. Never claim a review offer was saved.'}}}
        if turn['mode'] == 'plan':
            options['permission']['edit'] = 'deny'
        execution=runtime(task['actor_id'],turn['entry_id'],'GET','execution')
        if not execution['available']:
            options['permission']['bash']='deny'
            options['agent']['lumen-code']['prompt'] += (
                ' No build or test execution target is configured or available. '
                'Continue creating and editing actual project files with normal file tools. '
                'Do not run shell commands or claim executed tests, builds or a running preview. '
                'Offer the real files for review/download and explain that running commands needs an explicitly configured external target.')
        else:
            options['agent']['lumen-code']['prompt'] += (
                ' Shell commands run on the explicitly selected external SSH build machine. '
                'Use paths relative to the shell working directory; absolute paths from file tools refer to the server copy. '
                'Each command receives the current files and returns changed files after it ends. '
                'Do not claim build success without a successful real exit code. The integrated app preview is not available on this target.')
        runtime(task['actor_id'], turn['entry_id'], 'POST', 'open',
                dict(configuration=options, mode=turn['mode'], broker_port=native['port'], session_id=turn['session_id']))
        parts = [{'type': 'text', 'text': task['prompt']}]
        if materials:
            parts.append({'type': 'text', 'synthetic': True,
                'text': 'Selected Lumen material references. Read the relevant source portions with the material tool:\n'
                    + json.dumps(materials, default=str, ensure_ascii=False)})
        check()
        progress('OpenCode arbeitet in deiner privaten Projektfassung.')
        from .code_runtime_client import endpoint
        url = 'http://127.0.0.1:8033' + endpoint(task['actor_id'], turn['entry_id'], 'engine')
        response = asyncio.run(engine.session_response(url, None, turn['session_id'],
            {'agent': 'lumen-code', 'model': {'providerID': provider_id, 'modelID': model_id},
             'parts': parts}, native['check'], configuration, deadline=False,
            headers={'Authorization': 'Bearer ' + runtime_token()}))
        if not response.is_success:
            raise RuntimeError('OpenCode hat den Auftrag mit HTTP ' + str(response.status_code) + ' beendet.')
        reply = response.json()
        if error := reply['info'].get('error'):
            raise RuntimeError('OpenCode: ' + str(error.get('data', {}).get('message', error.get('name', 'Modellanfrage fehlgeschlagen.'))))
        result = completed_answer(reply)
        check()
        with connection(task['actor_id']) as db:
            task_origin(db, task['id'])
            changed = db.execute('''UPDATE tasks SET state='completed',result=%s,lease_until=NULL,
                revision=revision+1,updated=now() WHERE id=%s AND generation=%s AND state='running'
                AND lease_until>clock_timestamp() RETURNING id''', (result, task['id'], task['generation'])).fetchone()
            if not changed:
                raise RuntimeError('Der Code-Auftrag wurde inzwischen beendet.')
            event(db, task['data_owner'], 'task.completed', {'id': str(task['id'])})
