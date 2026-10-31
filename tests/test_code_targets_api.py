"""Only a full operator browser session can manage new execution targets."""
import pytest
from server import code_targets_api as api
from server.db import connection
from test_auth import account


@pytest.fixture
def operator(isolated_database):
    client,user=account()
    with connection() as db:db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    return client,user


def test_user_and_csrf_cannot_reach_target_management(operator,monkeypatch):
    admin,user=operator
    ordinary,_=account()
    monkeypatch.setattr(api,'runtime',lambda *_:pytest.fail('Unprivileged call reached runtime'))
    assert ordinary.get('/api/code-build-targets').status_code==403
    assert ordinary.post('/api/code-build-targets',json={}).status_code==403
    admin.headers.pop('X-Lumen-CSRF')
    assert admin.post('/api/code-build-targets',json={}).status_code==403


def test_operator_creation_owner_validation_and_nonreflecting_errors(operator,monkeypatch):
    admin,user=operator
    calls=[]
    def runtime(*args):calls.append(args);return {'id':'build-'+'1'*24}
    monkeypatch.setattr(api,'runtime',runtime)
    value=dict(title='Builder',owner=str(user['id']),hostname='host.invalid',port=22,user='builder',root='/srv/build',host_key='public test key')
    assert admin.post('/api/code-build-targets',json=value).status_code==200
    assert calls==[('POST','',value)]
    bad=admin.post('/api/code-build-targets',json=value|{'private_key':'synthetic-private-material'})
    assert bad.status_code==422 and 'synthetic-private-material' not in bad.text
    with connection() as db:db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
    assert admin.get('/api/code-build-targets').status_code==401


def test_revision_validation_happens_before_runtime(operator,monkeypatch):
    admin,_=operator
    monkeypatch.setattr(api,'runtime',lambda *_:pytest.fail('Bad revision reached runtime'))
    for payload in ({'revision':True},{'revision':0},{'revision':1,'owner':'another'}):
        assert admin.post('/api/code-build-targets/build-'+'1'*24+'/activate',json=payload).status_code==422
    assert admin.post('/api/code-build-targets/not-a-target/activate',json={'revision':1}).status_code==422


def test_inactive_owner_cannot_receive_a_new_grant(operator,monkeypatch):
    admin,_=operator
    _,owner=account()
    with connection() as db:db.execute('UPDATE users SET active=false WHERE id=%s',(owner['id'],))
    identity='build-'+'2'*24
    calls=[]
    def runtime(method,path,value=None):
        calls.append(method)
        assert method=='GET'
        return {'items':[{'id':identity,'owner':str(owner['id'])}]}
    monkeypatch.setattr(api,'runtime',runtime)
    response=admin.post('/api/code-build-targets/'+identity+'/activate',json={'revision':1})
    assert response.status_code==422 and calls==['GET']


def test_browser_program_is_operator_only_validated_and_revisioned(operator,monkeypatch):
    admin,user=operator;ordinary,_=account();calls=[]
    monkeypatch.setattr(api,'runtime',lambda *args:calls.append(args) or {})
    path='/api/code-build-targets/build-'+'1'*24+'/browser'
    program={'title':'Browser','command':['/home/test/browser']}
    assert ordinary.post(path,json={'revision':1,'program':program}).status_code==403
    assert admin.post(path,json={'revision':True,'program':program}).status_code==422
    assert admin.post(path,json={'revision':1,'program':{'command':['bad']}}).status_code==422
    assert admin.post(path,json={'revision':1,'program':program}).status_code==200
    assert admin.post(path,json={'revision':2,'program':None}).status_code==200
    assert len(calls)==2
