from uuid import UUID,uuid4
import pytest
from fastapi import HTTPException
from database import connection
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, invoke, running

pytestmark=pytest.mark.usefixtures('isolated_database')


def person(name='Mara Example',email='mara@example.test'):
    return dict(id=str(uuid4()),name=name,email=email,organization='Atelier',phone='+41 31 555 01 02',note='Nur synthetische Daten',favorite=False)


def test_contacts_are_sorted_and_trashed_without_losing_content():
    client,user=account();other,_=account()
    z=client.post('/api/inbox/contacts',json=person('Zoe')).json()
    a=client.post('/api/inbox/contacts',json=person('Anna','anna@example.test')).json()
    rows=client.get('/api/inbox/contacts').json()['items'];assert [r['name'] for r in rows]==['Anna','Zoe']
    assert client.get('/api/inbox/contacts/'+a['id']).json()['note']==a['note']
    assert other.get('/api/inbox/contacts/'+a['id']).status_code==404
    trashed=client.delete('/api/inbox/contacts/'+a['id']+'?revision=1');assert trashed.status_code==200
    assert trashed.json()['trashed']
    assert client.get('/api/inbox/contacts?trash=true').json()['items'][0]['id']==a['id']
    assert a['id'] not in [r['id'] for r in client.get('/api/inbox/contacts').json()['items']]
    assert client.put('/api/inbox/contacts/'+a['id'],json={**a,'revision':2}).status_code==409
    assert other.post('/api/inbox/contacts/'+a['id']+'/restore',json={'revision':2}).status_code==404
    assert client.post('/api/inbox/contacts/'+a['id']+'/restore',json={'revision':1}).status_code==409
    restored=client.post('/api/inbox/contacts/'+a['id']+'/restore',json={'revision':2}).json()
    assert restored['id']==a['id'] and restored['note']==a['note'] and not restored['trashed']
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM inbox_contacts').fetchone()['n']==2


def test_contact_tools_reuse_the_same_private_record_and_revision(drive_tools):
    client,user=account();other,stranger=account();task=running(client,user);contact=person()
    created=invoke(task,'lumen_inbox_contact_save',{'contact':contact})
    assert client.get('/api/inbox/contacts/'+created['id']).json()['name']==contact['name']
    # What a run reads of contacts may hold what others wrote: a run that only saves is another run.
    found=invoke(running(client,user),'lumen_inbox_contacts',{'search':'Mara'})
    assert found['items'][0]['id']==created['id']
    updated={k:v for k,v in created.items() if k!='url'};updated.update(name='Mara Updated',favorite=True)
    result=invoke(task,'lumen_inbox_contact_save',{'contact':updated})
    assert result['revision']==2
    with pytest.raises(HTTPException):invoke(task,'lumen_inbox_contact_save',{'contact':updated})
    with pytest.raises(HTTPException):invoke(running(other,stranger),'lumen_inbox_contact_archive',{'contact_id':created['id'],'revision':2})
    archived=invoke(task,'lumen_inbox_contact_archive',{'contact_id':created['id'],'revision':2})
    assert archived['trashed'] and not client.get('/api/inbox/contacts?favorite=true').json()['items']
    assert not any(r['email']==contact['email'] for r in client.get('/api/inbox/recipients?query=mara').json())


def test_phone_only_contact_and_legacy_payload_are_supported():
    client,user=account();body=person();body['email']=''
    row=client.post('/api/inbox/contacts',json=body);assert row.status_code==200,row.text
    assert row.json()['phone']==body['phone']
    assert client.get('/api/inbox/recipients?query=mara').json()==[]
    with connection(user['id']) as db:db.execute("UPDATE inbox_contacts SET payload=payload-'trashed' WHERE id=%s",(UUID(body['id']),))
    assert client.post('/api/inbox/contacts',json=body).status_code==200
    assert client.post('/api/inbox/contacts',json={**person(),'email':'not-an-email'}).status_code==422


def test_paired_inbox_contact_read_write_and_restore(monkeypatch,tmp_path):
    from test_desktop_inbox import connect
    client,user=account();device,desktop=connect(client,user)
    row=desktop.post('/api/inbox/contacts',json=person()).json()
    assert desktop.get('/api/inbox/contacts/'+row['id']).status_code==200
    assert desktop.get('/api/inbox/contacts/discovered').status_code==200
    archived=desktop.delete('/api/inbox/contacts/'+row['id']+'?revision=1').json()
    assert desktop.post('/api/inbox/contacts/'+row['id']+'/restore',json={'revision':archived['revision']}).status_code==200
    with connection() as db:db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    assert desktop.get('/api/inbox/contacts/'+row['id']).status_code==403


def test_contact_pagination_keeps_name_order_and_private_cursor():
    from psycopg.types.json import Jsonb
    client,user=account();other,_=account()
    with connection(user['id']) as db:
        for i in range(202):
            payload=person(f'Contact {i:03d}',f'person{i}@example.test');identity=payload.pop('id')
            payload['favorite']=i==201
            db.execute('INSERT INTO inbox_contacts(id,owner_id,payload) VALUES(%s,%s,%s)',(UUID(identity),user['id'],Jsonb(payload)))
    first=client.get('/api/inbox/contacts').json();assert len(first['items'])==200 and first['next']
    second=client.get('/api/inbox/contacts',params={'after':first['next']}).json()
    assert [r['name'] for r in second['items']]==['Contact 200','Contact 201'] and not second['next']
    assert client.get('/api/inbox/contacts?favorite=true').json()['items'][0]['name']=='Contact 201'
    assert other.get('/api/inbox/contacts',params={'after':first['next']}).status_code==409


def test_contact_mcp_tools_read_the_same_records_and_change_none(drive_tools):
    import paired_mcp as mcp
    from paired_mcp import token_user
    client,user=account()
    device=client.post('/api/devices',json={'name':'Contact test','capabilities':['inbox']}).json()
    token=mcp.caller.set(token_user(device['token']))
    try:
        item=client.post('/api/inbox/contacts',json=person()).json()
        mcp.unwatched(mcp.lumen_inbox_contact_save,person('Zoe','zoe@example.test'))
        assert mcp.lumen_inbox_contacts(search='Mara')['items'][0]['id']==item['id'] and mcp.lumen_inbox_contacts(search='Zoe')['items']==[]
        mcp.unwatched(mcp.lumen_inbox_contact_archive,item['id'],item['revision'])
        assert not client.get('/api/inbox/contacts/'+item['id']).json()['trashed'] and client.get('/api/inbox/contacts/'+item['id']).json()['revision']==1
    finally:mcp.caller.reset(token)
