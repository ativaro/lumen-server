"""Personal task reminders honor current project membership and notification delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from server.db import connection
from server.notification_delivery import Delivery, due as delivery_due
from test_auth import account
from test_projects import collection
from test_project_checklist import task
from test_rust_api import auth, rust_server as rust_server


def test_native_reminder_is_personal_and_obeys_quiet_hours(rust_server):
    owner,user=account()
    reader,person=account()
    project=collection(owner)['id']
    item=task(owner,project)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    preferences={'revision':0,'timezone':'Europe/Zurich','quiet_from':22,'quiet_until':8,'digest_hour':9,'modes':{}}
    reader.put('/api/notifications/delivery',json=preferences).raise_for_status()
    path='/api/project-collections/'+project+'/tasks/'+item['id']
    point=datetime.now(timezone.utc)+timedelta(hours=2)
    payload={'revision':item['revision'],'due':point.isoformat(),'phone':True}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:rust_server.put(path+'/reminder',headers=auth(reader),json=payload),range(2)))
    assert sorted(r.status_code for r in results)==[200,409],[(r.status_code,r.text) for r in results]
    value=next(r.json() for r in results if r.status_code==200)
    assert value==reader.get(path).json()
    assert value['reminder']['phone'] and owner.get(path).json()['reminder'] is None
    expected=delivery_due(Delivery(**{**preferences,'modes':{'reminder':'immediate'}}),'reminder',point)[1]
    with connection() as db:
        notice=db.execute('SELECT n.* FROM notifications n JOIN project_task_reminders r ON n.id=r.notification_id WHERE r.item_id=%s AND r.user_id=%s',(item['id'],person['id'])).fetchone()
        assert notice['push_pending'] and notice['push_mode']=='immediate'
        assert notice['push_after']==expected and notice['visible_after']==point
        assert notice['origin']=={'kind':'project','id':project,'item_id':item['id']}
        assert notice['user_id']==person['id']
    silent=rust_server.put(path+'/reminder',headers=auth(reader),json={**payload,'phone':False,'reminder_revision':value['reminder']['revision']})
    assert silent.status_code==200,silent.text
    value=silent.json()
    with connection() as db:
        assert db.execute('SELECT push_pending FROM notifications WHERE id=%s',(notice['id'],)).fetchone()['push_pending'] is False
    cancelled=rust_server.put(path+'/reminder',headers=auth(reader),json={'revision':item['revision'],'reminder_revision':value['reminder']['revision'],'due':None})
    assert cancelled.status_code==200,cancelled.text
    assert cancelled.json()['reminder'] is None
    with connection() as db:
        assert db.execute('SELECT resolved FROM notifications WHERE id=%s',(notice['id'],)).fetchone()['resolved']


def test_native_reminder_requires_future_aware_time_and_current_membership(rust_server):
    owner,user=account()
    reader,person=account()
    project=collection(owner)['id']
    item=task(owner,project)
    path='/api/project-collections/'+project+'/tasks/'+item['id']+'/reminder'
    for point in ('2026-01-01T12:00:00Z','2099-01-01T00:00:00Z','2027-01-01T00:00:00','invalid'):
        result=rust_server.put(path,headers=auth(owner),json={'revision':item['revision'],'due':point})
        assert result.status_code==422,result.text
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    due=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat()
    created=rust_server.put(path,headers=auth(reader),json={'revision':item['revision'],'due':due})
    assert created.status_code==200,created.text
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,person['id']))
    denied=rust_server.put(path,headers=auth(reader),json={'revision':item['revision'],'due':None})
    assert denied.status_code==404,denied.text
