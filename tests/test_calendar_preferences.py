from uuid import uuid4

from test_auth import account
from test_desktop_inbox import connect


def test_calendar_presentation_merges_without_resetting_inbox_or_other_fields():
    owner, user = account()
    foreign, _ = account()
    _, client = connect(owner, user)
    path = '/api/inbox/preferences/calendar'
    original = owner.get('/api/inbox/preferences').json()
    assert owner.put('/api/inbox/preferences', json={**original, 'notify_mail': True}).status_code == 200
    identity, second = str(uuid4()), str(uuid4())
    assert client.patch(path, json={'view': 'agenda', 'colors': {identity: 'blue'}}).status_code == 200
    assert client.patch(path, json={'visible': []}).json() == dict(view='agenda', visible=[], colors={identity: 'blue'},event_styles={})
    result = client.patch(path, json={'colors': {second: 'mint'}})
    assert result.json()['colors'] == {identity: 'blue', second: 'mint'}
    assert client.patch(path, json={'colors': {identity: None}}).json()['colors'] == {second: 'mint'}
    assert owner.get('/api/inbox/preferences').json()['notify_mail'] is True
    assert foreign.get(path).json() == dict(view='month', visible=None, colors={},event_styles={},week_start='monday',notify_calendar=False)
    assert client.get(path).json()['visible'] == []
    assert client.patch(path, json={'visible': None}).json()['visible'] is None
    for body in ({'view': 'anything'}, {'colors': {identity: 'javascript:bad'}}, {'visible': ['not-an-id']}, {'role': 'owner'}):
        assert client.patch(path, json=body).status_code == 422
    assert client.patch(path, json={'view': 'week'}, headers={'X-Lumen-CSRF': ''}).status_code == 403
    assert client.get('/api/documents').status_code == 403


def test_event_colors_and_labels_are_personal_and_merge_without_data_loss():
    owner,user=account();other,_=account();event,second=str(uuid4()),str(uuid4())
    path='/api/inbox/preferences/calendar'
    assert owner.patch(path,json={'event_styles':{event:{'color':'blue','labels':['Arbeit','Planung','arbeit']}}}).status_code==200
    assert owner.patch(path,json={'event_styles':{second:{'color':'rose','labels':[]}}}).json()['event_styles'][event]['labels']==['Arbeit','Planung']
    assert other.get(path).json()['event_styles']=={}
    assert owner.patch(path,json={'event_styles':{event:{'color':'javascript:bad'}}}).status_code==422
    assert owner.patch(path,json={'event_styles':{event:{'labels':['bad\nlabel']}}}).status_code==422
    assert owner.patch(path,json={'event_styles':{event:None}}).json()['event_styles']=={second:{'color':'rose','labels':[]}}
