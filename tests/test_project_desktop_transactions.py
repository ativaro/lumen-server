"""Real app credentials and SQL publication ordering; HTTP write allowlist is owned by auth."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import HTTPException
from starlette.requests import Request
from server.auth import current_user
from server.db import connection
from server import project_collections as projects,mobile_devices
from test_desktop_app_scopes import app_client,grant_all


def session_actor(app='projects'):
    owner,user,device,native=grant_all();client=app_client(native,user,device,app)
    from test_desktop_compose_pause import profile_path
    token=client.cookies.get('lumen_session')
    path=profile_path(token)
    request=Request(dict(type='http',method='GET',path=path,headers=[(b'cookie',('lumen_session='+token).encode())],route=SimpleNamespace(path=path)))
    actor=current_user(request)
    assert actor['desktop_app']==app and actor['admin'] is False
    return owner,user,device,client,actor


def absent(identity):
    with connection() as db:return db.execute('SELECT 1 FROM project_collections WHERE id=%s',(identity,)).fetchone() is None


@pytest.mark.parametrize('mode',['grants','logout','expiry','wrong_app','csrf','origin'])
def test_real_app_actor_cannot_publish_after_revocation_or_with_wrong_binding(isolated_database,monkeypatch,mode):
    owner,user,device,client,actor=session_actor('notes' if mode=='wrong_app' else 'projects')
    identity=uuid4()
    if mode=='grants':
        path='/api/devices/'+device['id']+'/data-access'
        owner.put(path,json=dict(areas=[],revision=owner.get(path).json()['revision'])).raise_for_status()
    elif mode=='logout':client.post('/api/auth/logout').raise_for_status()
    elif mode=='expiry':
        with connection() as db:db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE user_id=%s AND csrf=%s",(user['id'],actor['csrf']))
    elif mode=='csrf':actor=dict(actor,csrf='invalid')
    elif mode=='origin':monkeypatch.setenv('LUMEN_ORIGIN','https://other.test.invalid')
    with pytest.raises(HTTPException) as error:projects.create(projects.Create(id=identity,title='Must not publish'),actor)
    assert error.value.status_code==403 and absent(identity)


def test_genuine_project_app_actor_keeps_ids_and_idempotency_without_implicit_jobs(isolated_database):
    owner,user,device,client,actor=session_actor();identity=uuid4();body=projects.Create(id=identity,title='Scoped project')
    first=projects.create(body,actor);second=projects.create(body,actor)
    assert first['id']==second['id']==identity and second['revision']==1
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()
        assert not db.execute('SELECT 1 FROM project_items WHERE project_id=%s',(identity,)).fetchone()
    assert owner.get('/api/project-collections/'+str(identity)).json()['project']['title']=='Scoped project'


@pytest.mark.parametrize('mode',['grants','logout'])
def test_acquired_project_publish_fence_orders_real_concurrent_revocation(isolated_database,monkeypatch,mode):
    owner,user,device,client,actor=session_actor();identity=uuid4();guard=mobile_devices.lock
    reached,release=Event(),Event();writers=[]
    def held(db,value,area):
        guard(db,value,area)
        if value.get('desktop_app')=='projects':
            writers.append(db.info.backend_pid);reached.set();assert release.wait(5)
    monkeypatch.setattr(mobile_devices,'lock',held)
    path='/api/devices/'+device['id']+'/data-access';revision=owner.get(path).json()['revision']
    with ThreadPoolExecutor(max_workers=2) as pool:
        save=pool.submit(projects.create,projects.Create(id=identity,title='Ordered project'),actor)
        try:
            assert reached.wait(5) and len(writers)==1
            revoke=pool.submit(owner.put,path,json=dict(areas=[],revision=revision)) if mode=='grants' else pool.submit(client.post,'/api/auth/logout')
            deadline=monotonic()+4;blocked=False
            while monotonic()<deadline:
                with connection() as db:blocked=db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))',(writers[0],)).fetchone()
                if blocked:break
                release.wait(.01)
            assert blocked and not revoke.done()
            assert absent(identity)
        finally:release.set()
        saved=save.result(timeout=5);revoked=revoke.result(timeout=5)
    assert saved['id']==identity and revoked.status_code==200
    assert not absent(identity)
    with pytest.raises(HTTPException) as error:projects.create(projects.Create(id=uuid4(),title='After revocation'),actor)
    assert error.value.status_code==403
