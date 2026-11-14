from uuid import uuid4
from test_desktop_app_scopes import grant_all, app_client
from code_fixtures import case, credential




def test_fork_and_publish_save_their_entry_only_with_the_finished_runtime_step(isolated_database,code_runtime):
    from database import connection
    from test_auth import account
    client,user=account()
    entry=client.post('/api/code-library',json={'kind':'code','title':'Atomic source'}).json()
    base='/api/code-library/'+entry['id']+'/runtime'
    assert client.post(base+'/create',json={'entry_revision':1}).status_code==200
    failing=[True]
    def reply(method,path,body):
        if failing[0]:return 503,{'detail':'Die OpenCode-Projektlaufzeit ist nicht erreichbar.'}
        return 200,{'head':'b'*40}
    code_runtime.reply=reply
    def saved():
        with connection() as db:
            return db.execute('''SELECT e.kind,p.head,a.sha256 FROM code_library e LEFT JOIN code_native_projects p ON p.entry_id=e.id
                LEFT JOIN code_native_apps a ON a.entry_id=e.id WHERE e.owner_id=%s AND e.id<>%s ORDER BY e.kind''',(user['id'],entry['id'])).fetchall()
    fork={'title':'Atomic copy','branch':'lumen/atomic','operation_id':str(uuid4())}
    publish={'operation_id':str(uuid4()),'title':'Atomic app','path':'dist','sha256':'c'*64}
    assert client.post(base+'/fork',json=fork).status_code==503
    assert client.post(base+'/publish',json=publish).status_code==503
    assert saved()==[] and [item['id'] for item in client.get('/api/code-library').json()['items']]==[entry['id']]
    failing[0]=False
    copies=[client.post(base+'/fork',json=fork) for _ in range(2)]
    apps=[client.post(base+'/publish',json=publish) for _ in range(2)]
    assert all(response.status_code==200 for response in copies+apps),[response.text for response in copies+apps]
    assert copies[0].json()['id']==copies[1].json()['id'] and apps[0].json()['id']==apps[1].json()['id']
    assert saved()==[{'kind':'app','head':'b'*40,'sha256':'c'*64},{'kind':'code','head':'b'*40,'sha256':None}]
    # One refused and one finished publication reached the runtime; the repeat is answered from the saved app.
    assert [call['path'] for call in code_runtime.calls].count('publish')==2




