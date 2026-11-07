"""New source offers expose current metadata without reading or silently accepting content."""
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_project_chat import setup, start
from test_project_chat_file_updates import add_file, finish, updates
from test_rust_api import rust_server as rust_server, auth


@pytest.mark.parametrize('selected',[False,True])
def test_native_file_offers_match_selection_and_decisions(rust_server,monkeypatch,tmp_path,selected):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,project,note=setup()
    add_file(owner,user,project,'Already present.txt')
    project=owner.get('/api/project-collections/'+project['id']).json()['project']
    first=start(owner,project,sources=[{'id':note['id'],'kind':'note','revision':1}] if selected else None).json()['task']
    finish(first)
    new=add_file(owner,user,project,'New file.txt')
    later=add_file(owner,user,project,'Later file.txt')
    path=updates(project,first)
    result=rust_server.get(path,headers=auth(owner))
    assert result.status_code==200,result.text
    assert result.json()==owner.get(path).json()
    assert {r['id'] for r in result.json()['files']}=={new['id'],later['id']}
    outsider,_=account()
    assert rust_server.get(path,headers=auth(outsider)).status_code==404
    postponed=rust_server.post(path,headers=auth(owner),json={'action':'later','files':[later]})
    assert postponed.status_code==200,postponed.text
    assert postponed.json()==owner.get(path).json()
    assert next(f for f in postponed.json()['files'] if f['id']==later['id'])['deferred']
    skipped=rust_server.post(path,headers=auth(owner),json={'action':'skip','files':[new]})
    assert skipped.status_code==200,skipped.text
    assert [f['id'] for f in skipped.json()['files']]==[later['id']]
    stale=rust_server.post(path,headers=auth(owner),json={'action':'later','files':[new]})
    assert stale.status_code==409
    with connection() as db:
        assert not db.execute('SELECT 1 FROM assistant_tool_calls WHERE task_id=%s',(first['id'],)).fetchone()


def test_native_file_offer_withdrawal_and_running_turn(rust_server,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,project,note=setup()
    first=start(owner,project).json()['task']
    new=add_file(owner,user,project,'Never read.txt')
    path=updates(project,first)
    response=rust_server.post(path,headers=auth(owner),json={'action':'skip','files':[new]})
    assert response.status_code==409,response.text
    finish(first)
    with connection() as db:
        db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND resource_id=%s',(project['id'],new['id']))
    response=rust_server.get(path,headers=auth(owner))
    assert response.status_code==200,response.text
    assert response.json()=={'files':[]}
    bad=rust_server.post(path,headers=auth(owner),json={'action':'skip','files':[{'id':str(uuid4()),'revision':1}]})
    assert bad.status_code==409,bad.text


def test_native_file_offers_keep_desktop_app_scope(rust_server,monkeypatch,tmp_path):
    from test_desktop_project_chat import environment
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,device,native,app,project,note=environment(('projects','tasks','drive','notes'))
    first=start(app,project).json()['task']
    finish(first)
    chosen=add_file(owner,user,project,'Desktop source.txt')
    path=updates(project,first)
    actual=rust_server.get(path,headers=auth(app))
    assert actual.status_code==200,actual.text
    assert actual.json()==app.get(path).json()
    skipped=rust_server.post(path,headers=auth(app),json={'action':'skip','files':[chosen]})
    assert skipped.status_code==200,skipped.text
    assert skipped.json()=={'files':[]}


def test_native_file_offers_obey_mobile_drive_and_photos_grants(rust_server,monkeypatch,tmp_path):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    from test_photos import configure
    from server.data_ownership import DataOwner
    from test_project_collections import create
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,mobile,device=paired_mobile()
    project=create(owner)
    first=start(owner,project).json()['task']
    finish(first)
    normal=add_file(owner,user,project,'Drive material.txt')
    photo=add_file(owner,user,project,'Photo material.txt')
    folder=configure(owner,DataOwner(user['id']))
    with connection() as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(folder,photo['id']))
    path=updates(project,first)
    for areas,expected in ((['tasks','projects','drive'],normal),(['tasks','projects','photos'],photo)):
        grants(owner,device,areas)
        actual=rust_server.get(path,headers=auth(mobile))
        assert actual.status_code==200,actual.text
        assert actual.json()==mobile.get(path).json()
        assert [f['id'] for f in actual.json()['files']]==[expected['id']]
    grants(owner,device,['tasks'])
    assert rust_server.get(path,headers=auth(mobile)).status_code==403
