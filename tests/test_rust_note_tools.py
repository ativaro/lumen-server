"""Real Notes tool receipts enforce source consent and conversation audience."""
from uuid import uuid4
import pytest
from database import connection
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
    assert result=={'result':{'id':allowed['id'],'title':'Approved','body':'🙂'*16000,'revision':1,'holds_foreign':False}}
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
    import tool_dispatch as assistant_tools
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
    import tool_dispatch as assistant_tools
    client,user=account()
    source=client.post('/api/documents',json={'title':'Large original','body':'\x01'*200000,'ai_allowed':True}).json()
    task=running(client,user)
    arguments={'id':source['id'],'revision':1,'title':'Proposal','body':'Short change','manual_review':True}
    result=assistant_tools.invoke(task,'lumen_notes_propose_edit',arguments,receipt(task,'lumen_notes_propose_edit',arguments))
    assert result['before']['body']==source['body']
    assert result['body']=='Short change' and result['state']=='pending'






