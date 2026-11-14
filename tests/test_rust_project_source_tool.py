"""Actual source tool receipts, original bytes and concurrent authority changes."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import invoke, receipt, document_barrier as document_barrier
import native_tool as rust_tools
from database import connection
from file_fixtures import immutable_file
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






def test_project_image_expert_callback_uses_bound_page_receipt(reader):
    from document_fixtures import pdf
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
        # A cancelled run ends instead of publishing; the unlinked source is refused.
        assert denied.value.status_code == (403 if change == 'unlink' else 503)
