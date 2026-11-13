from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime,timedelta,timezone
import json
from uuid import uuid4
import pytest
from test_auth import account
from test_code_creation import plan,make
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_calendar_preview_once_due_and_manual_have_real_scheduler_semantics():
    a,user=account();day=(datetime.now(timezone.utc)+timedelta(days=2)).date().isoformat()
    clock=dict(kind='once',time='09:15',date=day,days=[0],month_day=1,minutes=60)
    preview=a.post('/api/code-library/clock-preview',json={'clock':clock,'timezone':'Europe/Zurich'});assert preview.status_code==200,preview.text
    assert len(preview.json()['next_runs'])==1 and preview.json()['writes'] is False
    p={**plan(),'clock':clock};entry=make(a,p);routine=a.get('/api/routines').json()[0]
    assert a.patch('/api/routines/'+routine['id'],json={'revision':routine['revision'],'enabled':True}).status_code==200
    with connection() as db:r=db.execute('SELECT * FROM routines WHERE id=%s',(routine['id'],)).fetchone()
    from native_worker import routine_tick as tick
    tick(r['next_run']+timedelta(seconds=1));tick(r['next_run']+timedelta(seconds=2))
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE routine_id=%s',(r['id'],)).fetchone()['n']==1
        assert db.execute('SELECT next_run FROM routines WHERE id=%s',(r['id'],)).fetchone()['next_run'] is None
    url='/api/code-library/'+entry['id'];p['clock']['kind']='manual'
    updated=a.put(url,json={**{k:entry[k] for k in ('kind','title','description','project_id','revision')},'definition':{**entry['definition'],'flow':json.dumps(p)}});assert updated.status_code==200,updated.text
    current=a.get('/api/routines').json()[0];assert not current['enabled']
    assert a.post('/api/code-library/clock-preview',json={'clock':p['clock'],'timezone':'Europe/Zurich'}).json()['next_runs']==[]
    assert a.post('/api/code-library/clock-preview',json={'clock':clock,'timezone':'Not/AZone'}).status_code==422


def test_calendar_dst_and_short_months():
    from server.code_clock import starts
    clock=dict(kind='daily',time='02:30',date='2030-01-01',days=[0],month_day=31,minutes=60)
    now=datetime(2027,3,27,12,tzinfo=timezone.utc).timestamp()
    dates=starts(clock,now,zone='Europe/Zurich');assert datetime.fromtimestamp(dates[0],timezone.utc).day==29
    clock['kind']='monthly';assert [datetime.fromtimestamp(v,timezone.utc).month for v in starts(clock,now)]==[3,5,7]
