"""Actual source tool receipts, original bytes and concurrent authority changes."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import invoke, receipt, document_barrier as document_barrier
import native_tool as rust_tools
from database import connection
from server.files import immutable_file
from test_project_chat import raw, start
from test_projects import collection
from test_rust_project_sources import link
from test_rust_api import rust_server as rust_server
from test_rust_document_read import reader as reader, ready as ready, environment as environment


def bound(owner, project):
    project = owner.get('/api/project-collections/'+project['id']).json()['project']
    response = start(owner, project, 'Read the selected sources.')
    response.raise_for_status()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s",
                   (response.json()['task']['id'],))
    return raw(response.json()['task']['id'])


def reference(task, user, project, ref, offset=0):
    import hashlib
    from server.context import read
    with connection(user['id']) as db:
        value = read(db, ref, destination=task['data_owner'], offset=offset)
    evidence = value.get('evidence', {'sha256':hashlib.sha256(value['text'].encode()).hexdigest(),
                                      'revision':ref['revision']})
    return {**value, 'source':{**ref, 'mode':'reference'}, 'provenance':evidence, 'project_id':project['id']}


@pytest.mark.parametrize('kind', ['note', 'conversation', 'txt', 'pdf', 'docx', 'xlsx', 'bin'])
def test_source_tool_matches_reference_and_preserves_original(reader, kind):
    from test_reader_office import documents
    from test_resource_text import pdf
    _, _, _, context = reader
    owner, user = context['owner'], context['user']
    project = collection(owner)
    source_kind = kind if kind in ('note', 'conversation') else 'file'
    if kind == 'note':
        source = owner.post('/api/documents', json={'title':'Unicode source', 'body':'漢字 🙂\n'*15000,
                                                  'ai_allowed':True}).json()
    elif kind == 'conversation':
        identity = uuid4()
        with connection() as db:
            row = db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,result,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Earlier analysis','Question','Answer','assistant','completed',%s,'fixture',%s) RETURNING context_revision",
                             (identity,user['data_owner'],user['id'],str(identity),identity)).fetchone()
        source = {'id':str(identity), 'revision':row['context_revision']}
    else:
        original = (pdf() if kind == 'pdf' else documents()[kind] if kind in ('docx','xlsx')
                    else '漢字 🙂\n'.encode()*15000 if kind == 'txt' else b'Actual binary bytes')
        source = immutable_file(uuid4(), user['data_owner'], user, 'Original.'+kind, original)
    link(owner, project['id'], source_kind, source['id'])
    task = bound(owner, project)
    ref = {'id':str(source['id']), 'kind':source_kind, 'revision':source.get('revision', source.get('version'))}
    expected = reference(task, user, project, ref)
    result = invoke(task, 'lumen_project_source_read', ref)
    assert result == expected
    if result['next_offset'] is not None:
        follow = invoke(task, 'lumen_project_source_read', {**ref, 'offset':result['next_offset']})
        assert follow == reference(task, user, project, ref, offset=result['next_offset'])
        assert follow['next_offset'] is None
    if source_kind == 'file':
        assert owner.get('/api/files/'+str(source['id'])+'/content').content == original
    if kind == 'conversation':
        assert result['provenance']['previous_ai_analysis']
    if kind == 'bin':
        assert result['content_status'] == 'metadata_only'
    with connection() as db:
        if kind == 'note':
            db.execute('UPDATE documents SET revision=revision+1 WHERE id=%s', (source['id'],))
        else:
            db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND resource_id=%s',
                       (project['id'], source['id']))
    with pytest.raises(HTTPException) as denied:
        invoke(task, 'lumen_project_source_read', ref)
    assert denied.value.status_code == (409 if kind == 'note' else 403)


def test_project_image_expert_callback_uses_bound_page_receipt(reader):
    from test_resource_text import pdf
    _, _, _, context = reader
    owner, user = context['owner'], context['user']
    project = collection(owner)
    source = immutable_file(uuid4(), user['data_owner'], user, 'Page.pdf', pdf())
    link(owner, project['id'], 'file', source['id'])
    task = bound(owner, project)
    args = {'id':str(source['id']), 'revision':1, 'question':'Describe this page'}
    call = receipt(task, 'lumen_project_source_describe', args)
    result = rust_tools.execute(task, 'lumen_project_source_describe', {**args, 'page':1}, call)
    assert result['_image']['mime_type'] == 'image/jpeg'
    assert result['project_id'] == project['id'] and result['source']['id'] == str(source['id'])
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s', (source['id'],))
    with pytest.raises(HTTPException):
        rust_tools.execute(task, 'lumen_project_source_describe', {**args, 'page':1}, call)


@pytest.mark.parametrize('withdrawn', [False, True])
def test_project_image_expert_rechecks_source_after_provider_response(reader, monkeypatch, withdrawn):
    from test_resource_text import pdf
    from server import engine, vision
    _, _, _, context = reader
    owner, user = context['owner'], context['user']
    project = collection(owner)
    source = immutable_file(uuid4(), user['data_owner'], user, 'Evidence.pdf', pdf())
    link(owner, project['id'], 'file', source['id'])
    task = bound(owner, project)
    config = {'provider':'synthetic', 'model':'synthetic/project-image'}
    monkeypatch.setattr(engine, 'load_config', lambda actor: {'vision':config})
    def inference(cfg, image, question, **kwargs):
        assert cfg == config and image['mime_type'] == 'image/jpeg'
        if withdrawn:
            with connection() as db:
                db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND resource_id=%s',
                           (project['id'],source['id']))
        return 'Synthetic visual interpretation'
    monkeypatch.setattr(vision, 'infer', inference)
    args = {'id':str(source['id']), 'revision':1, 'question':'Describe this source'}
    if withdrawn:
        with pytest.raises(HTTPException):
            invoke(task, 'lumen_project_source_describe', args)
    else:
        result = invoke(task, 'lumen_project_source_describe', args)
        assert result['text'] == 'Synthetic visual interpretation'
        assert result['derived_analysis'] and result['analysis_model'] == config['model']
        assert result['source']['id'] == str(source['id']) and '_image' not in result


@pytest.mark.parametrize('change', ['unlink', 'cancel'])
def test_source_tool_does_not_publish_after_concurrent_change(reader, document_barrier, change):
    _, _, _, context = reader
    owner, user = context['owner'], context['user']
    project = collection(owner)
    source = immutable_file(uuid4(), user['data_owner'], user, 'Delayed.txt', b'Private delayed source')
    link(owner, project['id'], 'file', source['id'])
    task = bound(owner, project)
    args = {'id':str(source['id']), 'kind':'file', 'revision':1}
    entered, release = document_barrier
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(invoke, task, 'lumen_project_source_read', args)
        try:
            deadline = monotonic()+10
            while not entered.exists() and monotonic()<deadline and not future.done():
                sleep(.01)
            assert entered.exists(), 'Decoder did not start'
            with connection() as db:
                db.execute("SET LOCAL lock_timeout='900ms'")
                if change == 'unlink':
                    db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND resource_id=%s',
                               (project['id'], source['id']))
                else:
                    db.execute("UPDATE tasks SET state='cancelled',generation=generation+1 WHERE id=%s", (task['id'],))
        finally:
            release.touch()
        with pytest.raises(HTTPException) as denied:
            future.result(timeout=15)
        assert denied.value.status_code == (403 if change == 'unlink' else 409)
