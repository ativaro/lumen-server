"""Watch metadata keeps per-user budgets and dates, without invoking a model."""
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
import pytest

from server.db import connection
from test_auth import account
from test_projects import collection
from test_project_watch import setup_watch
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import running, invoke_project_tool, drive_tools as drive_tools


@pytest.fixture(autouse=True)
def native_tools(drive_tools):
    yield


def test_native_watch_configuration_matches_budget_and_quiet_review(rust_server):
    owner,user,project,root,note,routine=setup_watch()
    path='/api/projects/'+project+'/watch'
    assert rust_server.get(path,headers=auth(owner)).json()['routine']['id']==routine['id']
    review=datetime.now(timezone.utc)+timedelta(hours=1)
    with connection() as db:
        db.execute("UPDATE routines SET next_review_at=%s,timezone='Europe/Zurich',quiet_start=22,quiet_end=8 WHERE id=%s",(review,routine['id']))
        db.execute('INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(%s,2)',(user['id'],))
        for i in range(2):
            identity=uuid4()
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id,routine_id,created) VALUES(%s,%s,%s,'Check','Synthetic check','assistant','completed',%s,'fixture',%s,%s,date_trunc('second',now())-%s*interval '1 hour'+interval '0.1234 seconds')",(identity,user['data_owner'],user['id'],str(identity),identity,routine['id'],i+1))
    actual=rust_server.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    from automation_policy_oracle import budget_status
    from server.routines import quiet_until
    with connection() as db:
        budget=budget_status(db,user['id'])
    assert actual.json()['routine']['budget']['daily_limit']==2
    assert datetime.fromisoformat(actual.json()['routine']['budget']['priority_resumes_at'])==budget['priority_resumes_at']
    effective=max(review,budget['priority_resumes_at'])
    expected=quiet_until(dict(timezone='Europe/Zurich',quiet_start=22,quiet_end=8),effective) or effective
    assert datetime.fromisoformat(actual.json()['routine']['effective_review_at'])==expected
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


def test_native_observation_pages_match_personal_budget(rust_server):
    owner,user,_,_,_,_=setup_watch()
    other,_=account()
    with connection() as db:
        for index in range(52):
            db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,watch_project,created,next_review_at) VALUES(%s,%s,%s,%s,'assistant','Test goal','document.changed',15,'0 9 * * *','Europe/Zurich',true,now()-%s*interval '1 second',CASE WHEN %s THEN date_trunc('second',now())+interval '1 day 0.1234 seconds' ELSE NULL END)",
                       (uuid4(),user['id'],user['data_owner'],'Synthetic '+str(index),index,index%2==0))
    for offset in (0,50,5000):
        path='/api/observations?offset='+str(offset)
        actual=rust_server.get(path,headers=auth(owner))
        assert actual.status_code==200,actual.text
        with connection() as db:
            expected=[str(row['id']) for row in db.execute('SELECT id FROM routines WHERE user_id=%s AND watch_project ORDER BY created DESC,id DESC LIMIT 50 OFFSET %s',(user['id'],offset))]
        assert [item['id'] for item in actual.json()['items']]==expected
        assert len(actual.json()['items'])<=50
    assert rust_server.get('/api/observations',headers=auth(other)).json()['items']==[]
    assert rust_server.get('/api/observations?offset=5001',headers=auth(owner)).status_code==422


def test_native_personal_observation_checks_current_mobile_source_grants(rust_server):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device=paired_mobile()
    note=owner.post('/api/documents',json={'title':'Selected note','body':'Do not include this body','ai_allowed':True}).json()
    identity=str(uuid4())
    body={'revision':0,'enabled':True,'title':'My topic','prompt':'Review relevant changes','source_ids':[note['id']]}
    saved=mobile.put('/api/observations/'+identity,json=body)
    assert saved.status_code==200,saved.text
    path='/api/observations/'+identity
    result=rust_server.get(path,headers=auth(mobile))
    assert result.status_code==200,result.text
    assert result.json()['id']==identity
    assert result.json()['source_ids']==[note['id']]
    assert 'Do not include this body' not in result.text
    # IDs are unique per table, not across note/file tables; check every matching kind.
    from server.files import immutable_file
    immutable_file(UUID(note['id']),user['data_owner'],user,'Separate private file.txt',b'Unrelated file')
    access='/api/devices/'+device+'/data-access'
    revision=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['tasks','notes'],'revision':revision}).raise_for_status()
    assert rust_server.get(path,headers=auth(mobile)).status_code==403
    assert mobile.get(path).status_code==403
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(note['id'],))
    stranger,_=account()
    assert rust_server.get(path,headers=auth(stranger)).status_code==404
    revision=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['tasks'],'revision':revision}).raise_for_status()
    assert rust_server.get(path,headers=auth(mobile)).status_code==403
    assert rust_server.get('/api/observations',headers=auth(mobile)).status_code==200


def test_native_personal_observation_tools_reuse_the_http_result(rust_server):
    from test_observation_control import observation
    owner,user=account()
    saved,note=observation(owner)
    task=running(owner,user)
    listed=invoke_project_tool(task,'lumen_observations_list',{'offset':0},uuid4())
    assert listed==owner.get('/api/observations').json()
    result=invoke_project_tool(task,'lumen_observation_read',{'id':saved['id']},uuid4())
    assert result==owner.get('/api/observations/'+saved['id']).json()
    assert note['body'] not in str(result)
    from fastapi import HTTPException
    other,outsider=account()
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(running(other,outsider),'lumen_observation_read',{'id':saved['id']},uuid4())
    assert denied.value.status_code==404


@pytest.mark.parametrize('mobile',[False,True])
def test_native_observation_tool_needs_the_current_source_grant(rust_server,mobile):
    from fastapi import HTTPException
    from test_observation_control import observation
    if mobile:
        from test_mobile_scopes import paired_mobile
        owner,user,client,device=paired_mobile()
    else:
        from test_project_sync import paired
        owner,user=account()
        _,paired_device=paired(owner,['tasks','memory'])
        client,device=owner,paired_device['id']
    saved,_=observation(owner)
    task=running(client,user,device)
    result=invoke_project_tool(task,'lumen_observation_read',{'id':saved['id']},uuid4())
    assert result['id']==saved['id']
    access='/api/devices/'+device+'/data-access'
    revision=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['tasks'],'revision':revision}).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        invoke_project_tool(task,'lumen_observation_read',{'id':saved['id']},uuid4())
    assert denied.value.status_code==403
    assert invoke_project_tool(task,'lumen_observations_list',{},uuid4())['items'][0]['id']==saved['id']
