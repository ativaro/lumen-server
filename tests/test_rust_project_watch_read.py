"""Watch metadata keeps per-user budgets and dates, without invoking a model."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_projects import collection
from test_project_watch import setup_watch
from test_rust_api import rust_server as rust_server, auth


def test_native_watch_configuration_matches_budget_and_quiet_review(rust_server):
    owner,user,project,root,note,routine=setup_watch()
    path='/api/projects/'+project+'/watch'
    assert rust_server.get(path,headers=auth(owner)).json()==owner.get(path).json()
    review=datetime.now(timezone.utc)+timedelta(hours=1)
    with connection() as db:
        db.execute("UPDATE routines SET next_review_at=%s,timezone='Europe/Zurich',quiet_start=22,quiet_end=8 WHERE id=%s",(review,routine['id']))
        db.execute('INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(%s,2)',(user['id'],))
        for i in range(2):
            identity=uuid4()
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id,routine_id,created) VALUES(%s,%s,%s,'Check','Synthetic check','assistant','completed',%s,'fixture',%s,%s,date_trunc('second',now())-%s*interval '1 hour'+interval '0.1234 seconds')",(identity,user['data_owner'],user['id'],str(identity),identity,routine['id'],i+1))
    actual=rust_server.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    expected=owner.get(path).json()
    assert actual.json()==expected,{k:(actual.json()['routine'].get(k),expected['routine'].get(k)) for k in expected['routine'] if actual.json()['routine'].get(k)!=expected['routine'].get(k)}
    assert actual.json()['routine']['budget']['remaining']==0
    other,_=account()
    assert rust_server.get(path,headers=auth(other)).status_code==404
    empty=collection(owner)['id']
    assert rust_server.get('/api/projects/'+empty+'/watch',headers=auth(owner)).json()=={'routine':None,'latest':None,'goal':'','project_revision':0}


def test_native_action_catalog_has_only_current_visible_actions(rust_server):
    owner,_=account()
    other,_=account()
    project=collection(owner)['id']
    for client,title in ((owner,'Visible'),(other,'Private')):
        result=client.post('/api/code-library',json={'kind':'tool','title':title,'definition':{'prompt':'Review the supplied text.'}})
        assert result.status_code==200,result.text
    path='/api/project-collections/'+project+'/tasks/actions'
    actual=rust_server.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    expected=owner.get(path).json()
    assert actual.json()==expected,{k:(actual.json()['routine'].get(k),expected['routine'].get(k)) for k in expected['routine'] if actual.json()['routine'].get(k)!=expected['routine'].get(k)}
    assert [v['title'] for v in actual.json()['items']]==['Visible']
    assert 'definition' not in actual.text
    assert rust_server.get(path+'?offset=-1',headers=auth(owner)).status_code==422
