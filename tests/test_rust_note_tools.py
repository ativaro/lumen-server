"""Real Notes tool receipts enforce source consent and conversation audience."""
from uuid import uuid4
import pytest
from server.db import connection
from test_auth import account
from test_account_sync import share
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_rust_tools import direct


def test_native_note_tool_reads_approved_bounded_current_sources(drive_tools):
    client,user=account()
    other,foreign=account()
    task=running(client,user)
    allowed=client.post('/api/documents',json={'title':'Approved','body':'🙂'*18000,'ai_allowed':True}).json()
    denied=client.post('/api/documents',json={'title':'Private','body':'Keep','ai_allowed':False}).json()
    alien=other.post('/api/documents',json={'title':'Foreign','body':'Never','ai_allowed':True}).json()
    call=receipt(task,'lumen_notes_read',{'id':allowed['id']})
    result=direct(drive_tools,task,call)
    assert result=={'result':{'id':allowed['id'],'title':'Approved','body':'🙂'*16000,'revision':1}}
    for identity in (denied['id'],alien['id'],str(uuid4())):
        result=direct(drive_tools,task,receipt(task,'lumen_notes_read',{'id':identity}))
        assert result['status']==404
    with connection() as db:
        db.execute('UPDATE documents SET ai_override=false WHERE id=%s',(allowed['id'],))
    assert direct(drive_tools,task,call)['status']==404


def test_native_note_tool_respects_all_conversation_readers(drive_tools):
    client,user=account()
    _,member=account()
    shared=share(user,member)
    task=running(client,user,destination=shared)
    private=client.post('/api/documents',json={'title':'Private source','body':'Never shared','ai_allowed':True}).json()
    result=direct(drive_tools,task,receipt(task,'lumen_notes_read',{'id':private['id']}))
    assert result['status']==403
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,private['id']))
    result=direct(drive_tools,task,receipt(task,'lumen_notes_read',{'id':private['id']}))
    assert result['result']['body']=='Never shared'


def test_native_note_proposal_is_pending_and_revision_bound(drive_tools):
    client,user=account()
    note=client.post('/api/documents',json={'title':'Original','body':'Keep','ai_allowed':True}).json()
    task=running(client,user)
    args={'id':note['id'],'revision':1,'title':'Proposed','body':'Reviewed replacement','reason':'User request','manual_review':True}
    result=direct(drive_tools,task,receipt(task,'lumen_notes_propose_edit',args))
    assert 'result' in result,result
    proposal=result['result']
    assert proposal['state']=='pending' and proposal['document_id']==note['id']
    assert proposal['before']['title']=='Original' and proposal['before']['body']=='Keep'
    assert proposal['before']['review']=={'reason':'User request','manual':True,'targets':[],'audience_expanded':False}
    assert client.get('/api/documents/'+note['id']).json()['body']=='Keep'
    changed=client.patch('/api/documents/'+note['id'],json={'revision':1,'title':'Original','body':'Changed'}).json()
    assert changed['revision']==2
    assert direct(drive_tools,task,receipt(task,'lumen_notes_propose_edit',args))['status']==409


def test_native_note_connections_escape_labels_and_keep_original(drive_tools):
    client,user=account()
    source=client.post('/api/documents',json={'title':'Source','body':'Keep source  \n','ai_allowed':True}).json()
    target=client.post('/api/documents',json={'title':'[A] \\ title\nNew line','body':'Evidence','ai_allowed':True}).json()
    task=running(client,user)
    args={'id':source['id'],'revision':1,'targets':[target['id'],target['id']],'reason':'Related evidence'}
    result=direct(drive_tools,task,receipt(task,'lumen_notes_propose_connections',args))
    assert 'result' in result,result
    proposal=result['result']
    assert proposal['body']=='Keep source\n\n- [\\[A\\] \\\\ title New line](/?document='+target['id']+')'
    assert proposal['before']['review']['manual'] is True
    assert proposal['before']['review']['targets']==[{'id':target['id'],'title':target['title'],'revision':1}]
    assert client.get('/api/documents/'+source['id']).json()['body']==source['body']


def test_native_and_existing_proposal_writes_share_atomic_quota(drive_tools):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from server import assistant_tools
    client,user=account()
    source=client.post('/api/documents',json={'title':'Source','body':'Kept','ai_allowed':True}).json()
    task=running(client,user)
    arguments={'id':source['id'],'revision':1,'title':'Proposal','body':'New text'}
    url='/api/tasks/'+str(task['id'])+'/proposals'
    request={'document_id':source['id'],'document_revision':1,'title':'Proposal','body':'New text'}
    for _ in range(9):
        assert client.post(url,json=request).status_code==200
    barrier=Barrier(2)
    def submit(native):
        barrier.wait(timeout=5)
        if native:
            try:
                assistant_tools.invoke(task,'lumen_notes_propose_edit',arguments,receipt(task,'lumen_notes_propose_edit',arguments))
                return 200
            except Exception as error:
                assert hasattr(error,'status_code'),type(error).__name__
                return error.status_code
        return client.post(url,json=request).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit,[True,False]))==[200,409]
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM proposals WHERE task_id=%s',(task['id'],)).fetchone()['n']==10


def test_native_proposal_keeps_large_existing_before_image(drive_tools):
    from server import assistant_tools
    client,user=account()
    source=client.post('/api/documents',json={'title':'Large original','body':'\x01'*200000,'ai_allowed':True}).json()
    task=running(client,user)
    arguments={'id':source['id'],'revision':1,'title':'Proposal','body':'Short change','manual_review':True}
    result=assistant_tools.invoke(task,'lumen_notes_propose_edit',arguments,receipt(task,'lumen_notes_propose_edit',arguments))
    assert result['before']['body']==source['body']
    assert result['body']=='Short change' and result['state']=='pending'


def test_native_note_search_matches_current_ranking_and_filters(drive_tools,monkeypatch,tmp_path):
    from fastapi.encoders import jsonable_encoder
    from server.memory_retrieval import notes
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    monkeypatch.setenv('LUMEN_MEMORY_HOME',str(tmp_path/'no-model'))
    client,user=account()
    other,person=account()
    shared=share(user,person,'reader')
    sources=[('Küche Plan','Renovierung der Küche, Lampen und Möbel'),('Küche Notizen','Lieferung am Montag'),('Travel','Train to Zürich'),('日本語','会議の準備と予定'),('Mixed unicode','ＣＡＦÉ Straße Łódź'),('Exact copy','Train to Zürich')]
    for title,body in sources:
        client.post('/api/documents',json={'title':title,'body':body,'ai_allowed':True}).raise_for_status()
    client.post('/api/documents',json={'title':'Blocked Küche','body':'Must never enter ranking','ai_allowed':False}).raise_for_status()
    other.post('/api/documents',json={'title':'Foreign Küche','body':'Must never enter ranking','ai_allowed':True}).raise_for_status()
    task=running(client,user)
    for arguments in ({},{'query':'Küche Renovierung'},{'query':'train'},{'query':'予定'},{'query':'café STRASSE'},{'query':'missing'},{'offset':4}):
        with connection(user['id']) as db:
            expected=notes(db,arguments.get('query',''),offset=arguments.get('offset',0),browse=True,destination=task['data_owner'])
        expected=jsonable_encoder([{k:r[k] for k in ('id','title','revision','collection','updated','excerpt') if k in r} for r in expected])
        result=direct(drive_tools,task,receipt(task,'lumen_notes_search',arguments))
        assert result=={'result':expected},arguments
    shared_task=running(client,user,destination=shared)
    result=direct(drive_tools,shared_task,receipt(shared_task,'lumen_notes_search',{}))
    assert result=={'result':[]}


@pytest.mark.parametrize("model_reply",["ready","failed","stale"])
@pytest.mark.parametrize("location",["configured","data"])
def test_native_note_search_uses_existing_private_encoder_protocol(drive_tools,monkeypatch,tmp_path,model_reply,location):
    import json
    import os
    import socket
    import struct
    import threading
    from fastapi.encoders import jsonable_encoder
    from server.memory_retrieval import notes
    from server.memory_service import cache_path
    from server.memory_index import Index
    from server.memory_core import Entry
    data=tmp_path/'data'
    root=data/'memory-search'
    root.mkdir(parents=True,mode=0o700)
    home=tmp_path/'model' if location=='configured' else root
    for name in ('env/bin/python','model/model.onnx','model/tokenizer.json'):
        path=home/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'synthetic-protocol-only')
    monkeypatch.setenv('LUMEN_DATA',str(data))
    if location=='configured':
        monkeypatch.setenv('LUMEN_MEMORY_HOME',str(home))
    else:
        monkeypatch.delenv('LUMEN_MEMORY_HOME',raising=False)
    client,user=account()
    first=client.post('/api/documents',json={'title':'Holiday plans','body':'Beach and train','ai_allowed':True}).json()
    second=client.post('/api/documents',json={'title':'Expedition gear','body':'Pack the bag','ai_allowed':True}).json()
    blocked=client.post('/api/documents',json={'title':'Hidden','body':'Must not reach encoder','ai_allowed':False}).json()
    task=running(client,user)
    server=socket.socket(socket.AF_UNIX)
    descriptor=os.open(root,os.O_DIRECTORY)
    server.bind(f'/proc/self/fd/{descriptor}/model.sock')
    os.close(descriptor)
    server.listen(2)
    server.settimeout(.2)
    stopped=threading.Event()
    seen=[]
    errors=[]
    def serve():
        try:
            while not stopped.is_set():
                try:
                    connection,_=server.accept()
                except socket.timeout:
                    continue
                with connection:
                    connection.settimeout(3)
                    def read(size):
                        result=b''
                        while len(result)<size:
                            block=connection.recv(size-len(result))
                            assert block
                            result+=block
                        return result
                    size=struct.unpack('!I',read(4))[0]
                    request=json.loads(read(size))
                    assert request['op']=='search' and request['home']==str(home)
                    assert request['boundary']==str(user['id']) and request['project']=='note'
                    assert {e['id'] for e in request['entries']}=={first['id'],second['id']}
                    assert blocked['id'] not in json.dumps(request)
                    index=Index(cache_path(data,str(user['id']),'note'))
                    try:
                        stored=dict((row[0],tuple(row[1:])) for row in index.db.execute('SELECT id,revision,digest FROM records'))
                        assert stored=={e['id']:(e['revision'],Index.digest(Entry(**e))) for e in request['entries']}
                    finally:
                        index.close()
                    seen.append(request)
                    revision='2' if model_reply=='stale' else '1'
                    result={'mode':'hybrid','reason':'','ready':2,'total':2,'scores':[[first['id'],revision,.95],[second['id'],revision,.65]],'excerpts':[[first['id'],revision,'Beach and train'],[second['id'],revision,'Pack the bag']]}
                    answer=json.dumps({'error':'synthetic failure'} if model_reply=='failed' else result).encode()
                    connection.sendall(struct.pack('!I',len(answer))+answer)
        except BaseException as error:
            errors.append(error)
    thread=threading.Thread(target=serve)
    thread.start()
    try:
        args={'query':'expedition'}
        from server import assistant_tools
        result={'result':assistant_tools.invoke(task,'lumen_notes_search',args,receipt(task,'lumen_notes_search',args))}
        native_status=json.loads((cache_path(data,str(user['id']),'note').parent/'status.json').read_text())
        assert native_status['mode']==('text' if model_reply=='failed' else 'hybrid')
        with connection(user['id']) as db:
            expected=notes(db,args['query'],browse=True,destination=task['data_owner'])
        expected=jsonable_encoder([{k:r[k] for k in ('id','title','revision','collection','updated','excerpt') if k in r} for r in expected])
        assert result=={'result':expected}
        assert len(seen)==2
        status=json.loads((cache_path(data,str(user['id']),'note').parent/'status.json').read_text())
        assert status['mode']==('text' if model_reply=='failed' else 'hybrid')
        assert cache_path(data,str(user['id']),'note').stat().st_mode & 0o777 == 0o600
    finally:
        stopped.set()
        thread.join(3)
        server.close()
    assert not thread.is_alive() and not errors,errors


def test_native_note_search_multilingual_rank_parity(drive_tools,monkeypatch,tmp_path,record_testsuite_property):
    import json
    import random
    import time
    from fastapi.encoders import jsonable_encoder
    from server.memory_retrieval import notes
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    monkeypatch.setenv('LUMEN_MEMORY_HOME',str(tmp_path/'missing-model'))
    client,user=account()
    rng=random.Random(1107)
    words=['Café','ＣＡＦÉ','Straße','STRASSE','Zürich','foo/bar','foo.bar','tag_name','é','e\u0301','日本語','東京','مرحبا','κόσμος','32','twenty-two']
    for _ in range(70):
        client.post('/api/documents',json={'title':' '.join(rng.choices(words,k=3)),'body':' '.join(rng.choices(words,k=14)),'ai_override':True}).raise_for_status()
    task=running(client,user)
    durations=[]
    for query in ['',' \u001c ',*words,'foo/bar Straße','東京 Café']:
        with connection(user['id']) as db:
            expected=notes(db,query,browse=True,destination=task['data_owner'])
        expected=jsonable_encoder([{k:r[k] for k in ('id','title','revision','collection','updated','excerpt') if k in r} for r in expected])
        start=time.perf_counter()
        actual=direct(drive_tools,task,receipt(task,'lumen_notes_search',{'query':query}))
        durations.append(time.perf_counter()-start)
        assert actual=={'result':expected},query
    assert max(durations)<2,durations
    record_testsuite_property('native_note_search_local',json.dumps({'queries':len(durations),'rows':70,'max_seconds':max(durations),'scope':'synthetic local CLI; no model or installed HTTPS claim'}))
