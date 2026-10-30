from test_auth import account
from test_calendar_sharing import event_body
from uuid import uuid4


def test_event_trash_preserves_series_source_and_revision():
    client,user=account()
    identity=client.post('/api/calendar/local',json=dict(id=str(uuid4()),title='Trash calendar')).json()['id']
    base='/api/calendar/local/'+identity
    event=event_body(repeat='weekly')
    assert client.post(base+'/events',json=event).status_code==200
    path=base+'/events/'+event['id']
    changed=client.patch(path+'/occurrence',json=dict(operation_id=str(uuid4()),revision=1,scope='one',occurrence=event['start'],event={**event,'repeat':'none','title':'Special appointment'}))
    assert changed.status_code==200,changed.text
    assert client.delete(path+'?revision=1').status_code==409
    removed=client.delete(path+'?revision=2')
    assert removed.status_code==200,removed.text
    assert removed.json()['revision']==3
    assert client.delete(path+'?revision=2').json()['revision']==3
    assert client.get(path).status_code==404
    assert client.get(base+'/events?start=2026-10-01&end=2026-11-01').json()['items']==[]
    trash=client.get(base+'/trash').json()
    assert trash['items'][0]['id']==event['id'] and trash['items'][0]['trashed']
    stranger,_=account()
    assert stranger.get(base+'/trash').status_code==404
    assert stranger.post(path+'/restore',json={'revision':3}).status_code==404
    assert client.post(path+'/restore',json={'revision':2}).status_code==409
    restored=client.post(path+'/restore',json={'revision':3})
    assert restored.status_code==200,restored.text
    assert restored.json()['revision']==4 and 'trashed' not in restored.json()
    assert client.post(path+'/restore',json={'revision':3}).json()['revision']==4
    rows=client.get(base+'/events?start=2026-10-01&end=2026-11-01').json()['items']
    assert rows[0]['title']=='Special appointment'


def test_cancelled_exception_is_visible_and_restorable_without_losing_its_content():
    client,_=account()
    identity=client.post('/api/calendar/local',json=dict(id=str(uuid4()),title='Exception trash')).json()['id']
    base='/api/calendar/local/'+identity
    event=event_body(repeat='weekly')
    assert client.post(base+'/events',json=event).status_code==200
    path=base+'/events/'+event['id']+'/occurrence'
    change=dict(operation_id=str(uuid4()),revision=1,scope='one',occurrence=event['start'],event={**event,'repeat':'none','title':'Preserved exception'})
    assert client.patch(path,json=change).status_code==200
    assert client.patch(path,json={**change,'operation_id':str(uuid4()),'revision':2,'action':'cancel','event':None}).status_code==200
    trash=client.get(base+'/trash').json()['items']
    assert trash[0]['title']=='Preserved exception' and trash[0]['occurrence_key']
    restore=dict(operation_id=str(uuid4()),revision=3,scope='one',occurrence=trash[0]['occurrence_key'],action='restore')
    result=client.patch(path,json=restore)
    assert result.status_code==200,result.text
    assert client.patch(path,json=restore).status_code==200
    assert client.get(base+'/trash').json()['items']==[]
    rows=client.get(base+'/events?start=2026-10-01&end=2026-11-01').json()['items']
    assert rows[0]['title']=='Preserved exception'


def test_trash_uses_current_calendar_role_and_revocation():
    owner,_=account()
    editor,user=account()
    identity=owner.post('/api/calendar/local',json=dict(id=str(uuid4()),title='Shared trash')).json()['id']
    base='/api/calendar/local/'+identity
    grant=owner.post(base+'/shares',json=dict(email=user['email'],role='editor',revision=1)).json()
    assert editor.post(base+'/membership',json=dict(grant_id=grant['id'],action='accept')).status_code==200
    event=event_body()
    assert owner.post(base+'/events',json=event).status_code==200
    path=base+'/events/'+event['id']
    assert owner.delete(path+'?revision=1').status_code==200
    assert editor.get(base+'/trash').json()['items'][0]['id']==event['id']
    assert editor.post(path+'/restore',json={'revision':2}).status_code==200
    share=owner.get(base+'/shares').json()[0]
    assert owner.put(base+'/shares/'+share['id'],json=dict(role='reader',revision=share['revision'])).status_code==200
    assert editor.get(base+'/trash').status_code==403
    assert editor.delete(path+'?revision=3').status_code==403
    share=owner.get(base+'/shares').json()[0]
    assert owner.delete(base+'/shares/'+share['id']+'?revision='+str(share['revision'])).status_code==200
    assert editor.post(path+'/restore',json={'revision':3}).status_code==404
