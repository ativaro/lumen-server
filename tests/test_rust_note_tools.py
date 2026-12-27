"""Real Notes tool receipts enforce source consent and conversation audience."""
from uuid import uuid4
import pytest
from database import connection
from test_auth import account
from test_account_sync import share
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_rust_tools import direct

# What one read of a note hands out (`READ_PAGE` in rust/src/note_tool.rs). A longer note is changed passage by
# passage or appended to, never replaced as a whole.
PAGE=12000


def long_note(client,length=20000):
    text='Anfang\n'+'Zeile\n'*((length-11)//6)
    text+='x'*(length-len(text)-4)+'Ende'
    note=client.post('/api/documents',json={'title':'Long','body':text,'ai_allowed':True}).json()
    return note,text


def propose(drive_tools,task,note,**change):
    return direct(drive_tools,task,receipt(task,'lumen_notes_propose_edit',{'id':note['id'],'revision':1,**change}))


def proposals(task):
    with connection() as db:
        return db.execute('SELECT count(*) n FROM proposals WHERE task_id=%s',(task['id'],)).fetchone()['n']


def test_native_note_tool_reads_approved_bounded_current_sources(drive_tools):
    client,user=account()
    other,foreign=account()
    task=running(client,user)
    allowed=client.post('/api/documents',json={'title':'Approved','body':'🙂'*18000,'ai_allowed':True}).json()
    denied=client.post('/api/documents',json={'title':'Private','body':'Keep','ai_allowed':False}).json()
    alien=other.post('/api/documents',json={'title':'Foreign','body':'Never','ai_allowed':True}).json()
    call=receipt(task,'lumen_notes_read',{'id':allowed['id']})
    result=direct(drive_tools,task,call)
    # A read hands out one part and says where it stops; the next part is read from there.
    assert result=={'result':{'id':allowed['id'],'title':'Approved','body':'🙂'*PAGE,'revision':1,'holds_foreign':False,'length':18000,'next_offset':PAGE}}
    rest=direct(drive_tools,task,receipt(task,'lumen_notes_read',{'id':allowed['id'],'offset':PAGE}))['result']
    assert rest['body']=='🙂'*(18000-PAGE) and rest['next_offset'] is None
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


def saved(client,note,revision,body,title=None):
    reply=client.patch('/api/documents/'+note['id'],json={'revision':revision,'title':title or note['title'],'body':body})
    reply.raise_for_status()
    return reply.json()


@pytest.mark.parametrize('change,expected',[
    ({'title':'Plan','body':'eins\nzwei\nDREI'},'EINS\nzwei\nDREI'),
    ({'replace':{'old':'drei','new':'DREI'}},'EINS\nzwei\nDREI'),
    ({'append':'vier'},'EINS\nzwei\ndrei\nvier'),
])
def test_a_change_is_prepared_beside_what_the_person_saved_meanwhile(drive_tools,change,expected):
    client,user=account()
    note=client.post('/api/documents',json={'title':'Plan','body':'eins\nzwei\ndrei','ai_allowed':True}).json()
    task=running(client,user)
    saved(client,note,1,'EINS\nzwei\ndrei')
    result=propose(drive_tools,task,note,manual_review=True,**change)
    assert 'result' in result,result
    proposal=result['result']
    assert proposal['document_revision']==2 and proposal['before']['body']=='EINS\nzwei\ndrei' and proposal['body']==expected


def test_a_change_of_the_same_place_lapses(drive_tools):
    client,user=account()
    note=client.post('/api/documents',json={'title':'Plan','body':'eins\nzwei\ndrei','ai_allowed':True}).json()
    task=running(client,user)
    saved(client,note,1,'eins\nzwei\ndrei!')
    for change,status in (({'title':'Plan','body':'eins\nzwei\nDREI'},409),({'replace':{'old':'drei\n','new':'x'}},409)):
        assert propose(drive_tools,task,note,**change)['status']==status,change
    assert proposals(task)==0


def test_an_allowed_change_goes_beside_what_was_saved_since_and_can_be_taken_back(drive_tools):
    client,user=account()
    note=client.post('/api/documents',json={'title':'Plan','body':'eins\nzwei\ndrei','ai_allowed':True}).json()
    task=running(client,user)
    proposal=propose(drive_tools,task,note,replace={'old':'drei','new':'DREI'},manual_review=True)['result']
    saved(client,note,1,'EINS\nzwei\ndrei')
    applied=client.post('/api/proposals/'+proposal['id']+'/approve',json={})
    assert applied.status_code==200,applied.text
    assert applied.json()['body']=='EINS\nzwei\nDREI'
    # The card shows what was really replaced and written.
    shown,=client.get('/api/tasks/'+str(task['id'])+'/proposals').json()
    assert (shown['before']['body'],shown['body'],shown['document_revision'])==('EINS\nzwei\ndrei','EINS\nzwei\nDREI',2)
    undone=client.post('/api/proposals/'+proposal['id']+'/undo',json={})
    assert undone.status_code==200 and undone.json()['body']=='EINS\nzwei\ndrei',undone.text
    # The same place saved since: the change lapses and nothing is written.
    again=propose(drive_tools,task,{**note,'id':note['id']},replace={'old':'zwei','new':'ZWEI'},manual_review=True)
    assert 'result' in again,again
    revision=client.get('/api/documents/'+note['id']).json()['revision']
    saved(client,note,revision,'EINS\nzwei?\ndrei')
    refused=client.post('/api/proposals/'+again['result']['id']+'/approve',json={})
    assert refused.status_code==409,refused.text
    assert client.get('/api/documents/'+note['id']).json()['body']=='EINS\nzwei?\ndrei'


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
    source=client.post('/api/documents',json={'title':'Large original','body':'\x01'*199000,'ai_allowed':True}).json()
    task=running(client,user)
    arguments={'id':source['id'],'revision':1,'append':'Short change','manual_review':True}
    result=assistant_tools.invoke(task,'lumen_notes_propose_edit',arguments,receipt(task,'lumen_notes_propose_edit',arguments))
    assert result['before']['body']==source['body']
    assert result['body']==source['body']+'\nShort change' and result['state']=='pending'


@pytest.mark.parametrize('change,changed',[
    ({'replace':{'old':'Anfang','new':'Neu'}},lambda text:'Neu'+text[6:]),
    ({'replace':{'old':'Ende','new':''}},lambda text:text[:-4]),
    ({'append':'- Milch'},lambda text:text+'\n- Milch'),
])
def test_a_long_note_keeps_its_end_when_lumen_changes_it(drive_tools,change,changed):
    client,user=account()
    note,text=long_note(client)
    task=running(client,user)
    result=propose(drive_tools,task,note,**change)
    assert 'result' in result,result
    proposal=result['result']
    # The card gets the whole note before and after: what is allowed is what it shows.
    listed,=client.get('/api/tasks/'+str(task['id'])+'/proposals').json()
    for shown in (proposal,listed):
        assert shown['title']=='Long' and shown['before']['body']==text and shown['body']==changed(text)
    assert client.get('/api/documents/'+note['id']).json()['body']==text
    client.post('/api/proposals/'+proposal['id']+'/approve',json={}).raise_for_status()
    assert client.get('/api/documents/'+note['id']).json()['body']==changed(text)


def test_a_long_note_is_never_replaced_as_a_whole(drive_tools):
    client,user=account()
    note,text=long_note(client)
    task=running(client,user)
    read=direct(drive_tools,task,receipt(task,'lumen_notes_read',{'id':note['id']}))['result']
    assert read['next_offset']==PAGE and read['length']==len(text) and read['body']==text[:PAGE]
    # What a run would send that took the part it read for the note.
    result=propose(drive_tools,task,note,title='Long',body=read['body'].replace('Anfang','Neu'))
    assert result['status']==409 and '„replace“' in result['detail'] and '„append“' in result['detail'],result
    # The route the paired program and the page use has the same rule.
    reply=client.post('/api/tasks/'+str(task['id'])+'/proposals',
        json={'document_id':note['id'],'document_revision':1,'title':'Long','body':'Short'})
    assert reply.status_code==409,reply.text
    assert proposals(task)==0
    # A note one read shows completely may still be replaced as a whole.
    whole,_=long_note(client,PAGE)
    assert propose(drive_tools,task,whole,title='Long',body='New text')['result']['body']=='New text'


def test_a_passage_must_stand_in_the_note_exactly_once(drive_tools):
    client,user=account()
    note,text=long_note(client)
    task=running(client,user)
    for passage in ('Zeile','fehlt','Zeile\nZeile'):
        result=propose(drive_tools,task,note,replace={'old':passage,'new':'x'})
        assert result['status']==409 and 'genau einmal' in result['detail'],(passage,result)
    for change in ({'replace':{'old':'','new':'x'}},{'body':'x','title':'Long','append':'y'},{'append':''},{},
                   {'replace':{'old':'Anfang','new':'x'},'append':'y'},{'body':'x'}):
        assert propose(drive_tools,task,note,**change)['status']==422,change
    assert proposals(task)==0
    # Windows line ends: the passage is found as it is read.
    windows=client.post('/api/documents',json={'title':'Windows','body':'a\r\nb\r\nc','ai_allowed':True}).json()
    result=propose(drive_tools,task,windows,replace={'old':'a\nb','new':'d\ne'},manual_review=True)
    assert result['result']['body']=='d\r\ne\r\nc',result


def test_connections_of_a_long_note_change_nothing_else(drive_tools):
    client,user=account()
    note,text=long_note(client,30000)
    target=client.post('/api/documents',json={'title':'Target','body':'Evidence','ai_allowed':True}).json()
    task=running(client,user)
    args={'id':note['id'],'revision':1,'targets':[target['id']],'reason':'Related evidence'}
    result=direct(drive_tools,task,receipt(task,'lumen_notes_propose_connections',args))
    assert 'result' in result,result
    expected=text+'\n\n- [Target](/?document='+target['id']+')'
    assert result['result']['body']==expected and result['result']['before']['body']==text
    client.post('/api/proposals/'+result['result']['id']+'/approve',json={}).raise_for_status()
    assert client.get('/api/documents/'+note['id']).json()['body']==expected
    # The link is found wherever it stands.
    again=direct(drive_tools,task,receipt(task,'lumen_notes_propose_connections',{**args,'revision':2}))
    assert again['status']==409,again






