"""Internal owner fields cannot be supplied by clients."""
from uuid import uuid4
import pytest
from pydantic import ValidationError
from database import DataOwner






def test_web_and_native_response_roundtrips_reject_only_internal_targets(isolated_database):
    from fastapi.testclient import TestClient
    from gateway_app import app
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

    for key in ('data_owner','owner_user_id','owner_project_id'):
        for client,method,path,value in ((owner,'patch',route,{**note,'body':'Must not write'}),
                                         (owner,'put',household,{**row,'notes':'Must not write'}),
                                         (native,'post',native_route,{**body,'body':'Must not write','revision':2})):
            rejected = getattr(client,method)(path,json={**value,key:str(uuid4())})
            assert rejected.status_code == 422, rejected.text
    assert owner.get(route).json()['body'] == 'Web edit'
    assert next(item for item in owner.get('/api/household').json() if item['id']==identity)['notes'] == 'Web edit'
    assert native.get(native_route).json()['body'] == 'Native edit'
