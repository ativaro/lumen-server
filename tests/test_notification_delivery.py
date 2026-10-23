from datetime import datetime, timezone
from server import notifications
from server.notification_delivery import Delivery,due
from server.db import connection
from test_auth import account


def test_quiet_hours_and_one_digest_window_across_timezones():
    value=Delivery(revision=0,timezone='Europe/Zurich',modes={'question':'immediate','result':'digest'})
    now=datetime(2026,10,23,21,30,tzinfo=timezone.utc)
    assert due(value,'question',now)[1]==datetime(2026,10,24,6,tzinfo=timezone.utc)
    assert due(value,'result',now)[1]==datetime(2026,10,24,7,tzinfo=timezone.utc)
    assert due(value,'result',now+__import__('datetime').timedelta(minutes=10))[1]==due(value,'result',now)[1]
    assert due(value,'problem',now)[0]=='inbox'


def test_delivery_requires_explicit_choice_and_stale_changes_do_not_overwrite():
    owner,user=account()
    other,_=account()
    value=owner.get('/api/notifications/delivery').json()
    assert value['revision']==0 and value['modes']=={}
    with connection(user['id']) as db:
        first=notifications.publish(db,user['id'],user['workspace_id'],'Ohne Push',kind='question')
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    value.update(modes={'question':'immediate','result':'digest'},quiet_from=0,quiet_until=0)
    saved=owner.put('/api/notifications/delivery',json=value)
    assert saved.status_code==200,saved.text
    assert owner.put('/api/notifications/delivery',json=value).status_code==409
    with connection(user['id']) as db:
        first=notifications.publish(db,user['id'],user['workspace_id'],'Mit Push',kind='question')
        assert db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    current=saved.json();current['modes']['question']='inbox'
    owner.put('/api/notifications/delivery',json=current).raise_for_status()
    with connection(user['id']) as db:
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    assert other.get('/api/notifications/delivery').json()['modes']=={}
    assert owner.put('/api/notifications/delivery',json={**current,'timezone':'bad'}).status_code==422
