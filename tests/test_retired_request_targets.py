"""Old queued destinations must not silently fall back to the current account."""
from uuid import uuid4
import pytest
from pydantic import ValidationError
from server.content import Collection, Document, DocumentRequest, Edit
from server.data_ownership import DataOwner
from server.household import Entry
from server.knowledge_permissions import Permission
from server.note_collections_sync import Folders
from server.note_sync import Change
from server.sources import Source


@pytest.mark.parametrize('model,valid', [
    (Collection, dict(collection='Notes')),
    (Edit, dict(revision=1,title='Keep',body='Keep')),
    (Permission, dict(collection='Notes',allowed=True,revision=0)),
    (Folders, dict(before=[],after=['Notes'])),
    (Change, dict(revision=0,title='Keep',body='Keep')),
    (Source, dict(root_key='fixture')),
    (Entry, dict(id=uuid4(),title='Keep')),
])
@pytest.mark.parametrize('key', ['workspace', 'workspace_id', 'data_owner', 'owner_user_id', 'owner_project_id', 'legacy_receipt_owner'])
def test_retired_or_internal_destination_is_rejected(model,valid,key):
    assert model(**valid)
    with pytest.raises(ValidationError) as caught:
        model(**valid, **{key:str(uuid4())})
    assert [error['type'] for error in caught.value.errors()] == ['value_error']


def test_existing_web_response_roundtrips_keep_ignoring_display_fields():
    note = Edit(revision=1,title='Keep',body='Keep',id=str(uuid4()),kind='note',can_write=True,
                note_path='Keep.md',author_id=str(uuid4()),memory_meta={})
    assert note.model_dump()['body'] == 'Keep' and 'can_write' not in note.model_dump()
    entry = Entry(id=uuid4(),title='Keep',can_write=True,linked_files=[],updated='display only')
    assert entry.model_dump()['title'] == 'Keep' and 'linked_files' not in entry.model_dump()
    owner = DataOwner(uuid4())
    assert Document(data_owner=owner,title='Internal').data_owner == owner
    with pytest.raises(ValidationError):
        DocumentRequest(data_owner=owner,title='Not a public target')


def test_web_and_native_response_roundtrips_reject_only_removed_targets(isolated_database):
    from fastapi.testclient import TestClient
    from server.app import app
    from test_auth import account

    owner, _ = account()
    created = owner.post('/api/documents', json=dict(title='Web note', body='Original'))
    assert created.status_code == 200, created.text
    note = created.json()
    assert note['can_write'] is True
    route = '/api/documents/' + note['id']
    saved = owner.patch(route, json={**note, 'body':'Web edit'})
    assert saved.status_code == 200, saved.text
    note = saved.json()
    assert note['body'] == 'Web edit' and note['revision'] == 2

    identity = str(uuid4())
    household = '/api/household/' + identity
    created = owner.put(household, json=dict(id=identity, title='Contract'))
    assert created.status_code == 200, created.text
    row = next(item for item in owner.get('/api/household').json() if item['id'] == identity)
    assert row['can_write'] is True and row['linked_files'] == []
    saved = owner.put(household, json={**row, 'notes':'Web edit'})
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row['notes'] == 'Web edit' and row['revision'] == 2

    device = owner.post('/api/devices', json=dict(name='Native Notes',capabilities=['notes'])).json()
    native = TestClient(app, headers={'Authorization':'Bearer ' + device['token']})
    native_route = '/bridge/notes/' + str(uuid4())
    body = dict(title='Native note', body='Native original', revision=0)
    created = native.post(native_route, json=body)
    assert created.status_code == 200, created.text
    assert created.json()['applied'] and created.json()['note']['revision'] == 1
    body.update(body='Native edit',revision=1)
    saved = native.post(native_route, json=body)
    assert saved.status_code == 200 and saved.json()['applied'], saved.text
    assert saved.json()['note']['revision'] == 2

    for key in ('workspace','workspace_id','data_owner','owner_user_id','owner_project_id','legacy_receipt_owner'):
        for client,method,path,value in ((owner,'patch',route,{**note,'body':'Must not write'}),
                                         (owner,'put',household,{**row,'notes':'Must not write'}),
                                         (native,'post',native_route,{**body,'body':'Must not write','revision':2})):
            rejected = getattr(client,method)(path,json={**value,key:str(uuid4())})
            assert rejected.status_code == 422, rejected.text
    assert owner.get(route).json()['body'] == 'Web edit'
    assert next(item for item in owner.get('/api/household').json() if item['id']==identity)['notes'] == 'Web edit'
    assert native.get(native_route).json()['body'] == 'Native edit'
