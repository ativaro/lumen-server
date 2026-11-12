from uuid import uuid4
from server import engine
from test_desktop_app_scopes import grant_all, app_client
from code_fixtures import case, credential


def test_shared_app_session_uses_all_code_workflow_routes(isolated_database,monkeypatch,code_runtime):
    owner,user,device,native=grant_all()
    access='/api/devices/'+device['id']+'/data-access'
    current=owner.get(access).json()
    assert owner.put(access,json={'areas':['code','artifacts','tasks'],'revision':current['revision']}).status_code==200
    entry=owner.post('/api/code-library',json={'kind':'code','title':'Shared Code'}).json()
    client=app_client(native,user,device,'code')
    base='/api/code-library/'+entry['id']+'/runtime'
    def runtime(method,path,value):
        if path=='parallel':return 200,{'source':None,'children':[]}
        if path=='merge-fork':return 200,{'merged':True,'conflicts':[]}
        if path=='git':return 200,{'id':'synthetic-git'}
        if path=='execution-check':return 200,{'ready':True,'target':'builder'}
        return 200,{'head':'a'*40,'target':'builder','available':True,'items':[]}
    code_runtime.reply=runtime
    monkeypatch.setattr(engine,'load_config',lambda *a:{'provider':'test','model':'test/model'})
    monkeypatch.setattr(engine,'models',lambda **kw:[{'id':'test/model','name':'Test'}])
    response=client.post(base+'/create',json={'entry_revision':1})
    assert response.status_code==200,response.text
    for route in ('models','parallel'):
        response=client.get(base+'/'+route);assert response.status_code==200,response.text
    for route,body in [('git',{'operation':'inspect'}),('execution',{'target':'builder'}),('execution/check',{'target':'builder'})]:
        response=client.post(base+'/'+route,json=body);assert response.status_code==200,response.text
    child=client.post(base+'/fork',json={'title':'Independent','branch':'lumen/parallel','operation_id':str(uuid4())})
    assert child.status_code==200,child.text
    response=client.post(base+'/merge-fork',json={'other':child.json()['id']})
    assert response.status_code==200,response.text
    path='/api/devices/'+device['id']+'/data-access'
    value=owner.get(path).json()
    assert owner.put(path,json={'areas':['notes'],'revision':value['revision']}).status_code==200
    assert client.get(base+'/models').status_code==403


def test_mobile_runtime_paths_require_code_tasks_and_artifacts():
    from server.mobile_app_routes import areas
    for method,path in [('GET','/api/code-library/{identity}/runtime/models'),('POST','/api/code-library/{identity}/runtime/fork'),('POST','/api/code-library/{identity}/runtime/git'),('GET','/api/code-library/{identity}/runtime/{path:path}')]:
        assert set(areas(method,path))=={'code','tasks','artifacts'}


def test_mobile_cookie_reaches_shared_code_without_widening_grants(case,monkeypatch,code_runtime):
    phone,user,_=credential(case,'mobile',['code','tasks','artifacts'])
    entry=case[4]
    monkeypatch.setattr(engine,'load_config',lambda *a:{'provider':'test','model':'test/model'})
    monkeypatch.setattr(engine,'models',lambda **kw:[{'id':'test/model','name':'Test'}])
    base='/api/code-library/'+entry['id']+'/runtime'
    response=phone.post(base+'/create',json={'entry_revision':1})
    assert response.status_code==200,response.text
    response=phone.get(base+'/models')
    assert response.status_code==200,response.text
    assert response.json()['selected']=='test/model'
