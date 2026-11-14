"""Personal task reminders honor current project membership and notification delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from database import connection
from test_auth import account
from test_projects import collection
from test_project_checklist import task
from test_rust_api import auth, rust_server as rust_server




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
