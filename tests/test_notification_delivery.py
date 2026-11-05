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
        first=notifications.publish(db,user['id'],user['data_owner'],'Ohne Push',kind='question')
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    value.update(modes={'question':'immediate','result':'digest'},quiet_from=0,quiet_until=0)
    saved=owner.put('/api/notifications/delivery',json=value)
    assert saved.status_code==200,saved.text
    assert owner.put('/api/notifications/delivery',json=value).status_code==409
    with connection(user['id']) as db:
        first=notifications.publish(db,user['id'],user['data_owner'],'Mit Push',kind='question')
        assert db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    current=saved.json();current['modes']['question']='inbox'
    owner.put('/api/notifications/delivery',json=current).raise_for_status()
    with connection(user['id']) as db:
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s',(first,)).fetchone()['push_pending']
    assert other.get('/api/notifications/delivery').json()['modes']=={}
    assert owner.put('/api/notifications/delivery',json={**current,'timezone':'bad'}).status_code==422


def test_existing_pending_hints_follow_new_quiet_rules_without_resending_history():
    owner,user=account()
    config=owner.get('/api/notifications/delivery').json()
    config.update(modes={'result':'immediate'},quiet_from=0,quiet_until=0)
    config=owner.put('/api/notifications/delivery',json=config).json()
    with connection(user['id']) as db:
        pending=notifications.publish(db,user['id'],user['data_owner'],'Wartet noch',kind='result')
        delivered=notifications.publish(db,user['id'],user['data_owner'],'Schon zugestellt',kind='result')
        db.execute('UPDATE notifications SET push_pending=false WHERE id=%s',(delivered,))
    config['modes']['result']='digest'
    config=owner.put('/api/notifications/delivery',json=config).json()
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM notifications WHERE id=%s',(pending,)).fetchone()
        assert row['push_pending'] and row['push_mode']=='digest' and row['push_after']>datetime.now(timezone.utc)
        assert not db.execute('SELECT push_pending FROM notifications WHERE id=%s',(delivered,)).fetchone()['push_pending']


def test_reminder_uses_its_due_time_and_legacy_proactive_switch_matches_delivery():
    from datetime import timedelta
    from uuid import uuid4
    owner,user=account()
    config=owner.get('/api/notifications/delivery').json()
    config.update(modes={'reminder':'immediate','suggestion':'digest'},quiet_from=0,quiet_until=0)
    config=owner.put('/api/notifications/delivery',json=config).json()
    assert owner.get('/api/notifications/preferences').json()['proactive_push']
    due_time=datetime.now(timezone.utc)+timedelta(hours=1)
    row=owner.post('/api/notifications/reminders',json={'title':'Erinnerung','due':due_time.isoformat(),'idempotency_key':str(uuid4())}).json()
    with connection(user['id']) as db:
        pending=db.execute('SELECT push_pending,push_after FROM notifications WHERE id=%s',(row['id'],)).fetchone()
        assert pending['push_pending'] and pending['push_after']==due_time
    owner.put('/api/notifications/preferences',json={'revision':config['revision'],'proactive_push':False}).raise_for_status()
    assert owner.get('/api/notifications/delivery').json()['modes']['suggestion']=='inbox'


def test_saved_quiet_window_survives_clock_changes_and_process_reconstruction():
    from server.routines import quiet_until
    for stamp, end, expected in [
        ('2027-03-28T00:30:00+00:00', 2, '2027-03-28T01:00:00+00:00'),
        ('2026-10-25T00:30:00+00:00', 3, '2026-10-25T02:00:00+00:00'),
        ('2026-10-25T01:30:00+00:00', 3, '2026-10-25T02:00:00+00:00'),
    ]:
        now=datetime.fromisoformat(stamp)
        saved=Delivery(revision=1,timezone='Europe/Zurich',quiet_from=22,quiet_until=end,modes={'question':'immediate'})
        restored=Delivery.model_validate_json(saved.model_dump_json())
        assert due(restored,'question',now)[1]==datetime.fromisoformat(expected)
        routine={'timezone':restored.timezone,'quiet_start':restored.quiet_from,'quiet_end':restored.quiet_until}
        assert quiet_until(routine,now).astimezone(timezone.utc)==datetime.fromisoformat(expected)
