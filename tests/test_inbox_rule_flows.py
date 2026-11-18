import json
from uuid import UUID, uuid4
from database import connection
from test_auth import account
from test_inbox import setup
from code_plans import node, plan
from test_code_runtime_v3 import start, advance
from test_rust_mail_folders import imap_server as imap_server


def mailbox(monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    row=dict(uid=10,validity='11',folder='INBOX',subject='Offerte',sender='Mara <mara@example.test>',to='alex@example.test',sent='',body='Bitte prüfen.',attachments=[])
    source=dict(kind='message',text='',trigger=dict(kind='message',account_id=cfg['id'],mailbox='INBOX',sender='',sample=dict(uid=10,validity='11')))
    return owner,user,cfg,row,source


def serve(imap_server,cfg,row):
    """The native runs read the sample `row` from this IMAP server, as in test_inbox_companions."""
    from test_rust_mail_body import leaf
    with connection() as db:
        db.execute('UPDATE mail_targets SET host=%s,port=%s,tls=%s WHERE id=%s',(imap_server['host'],imap_server['port'],imap_server['tls'],cfg['imap_target']))
    content=row['body'].encode()
    header='From: {sender}\r\nTo: {to}\r\nSubject: {subject}\r\n\r\n'.format(**row).encode()
    imap_server.update(validity=int(row['validity']),messages={row['uid']:header},bodystructure=leaf('text/plain',content),body_parts={'1':content})








def test_empty_legacy_store_retirement_refuses_existing_rules(isolated_database):
    from pathlib import Path
    import pytest
    import psycopg
    sql=(Path(__file__).resolve().parents[1]/'server/migrations/183_inbox_rules_shared_code.sql').read_text()
    with connection() as db:
        db.execute('CREATE TABLE inbox_rules (id int)');db.execute('INSERT INTO inbox_rules VALUES(1)')
    with pytest.raises(psycopg.errors.RaiseException):
        with connection() as db:db.execute(sql)
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM inbox_rules').fetchone()['n']==1
        db.execute('DELETE FROM inbox_rules');db.execute(sql)
        assert db.execute("SELECT to_regclass('inbox_rules') AS table").fetchone()['table'] is None




def test_common_scheduler_labels_only_new_mail_once(imap_server,monkeypatch,tmp_path,isolated_database):
    from datetime import datetime,timedelta,timezone
    from code_clock import tick as clock
    from test_code_triggers_v3 import test_saved,enable,due
    from test_rust_mail_folders import mailbox as real_mailbox
    from test_rust_mail_body import mixed
    # The native run reads the same real IMAP server as the scheduler.
    mixed(imap_server);owner,user,cfg,_=real_mailbox(imap_server,monkeypatch,tmp_path)
    source=dict(kind='message',text='',trigger=dict(kind='message',account_id=cfg['id'],mailbox='INBOX',sender='',sample=dict(uid=1,validity='7')))
    item=owner.post('/api/inbox/rules',json=dict(id=str(uuid4()),name='New only',plan=plan(source,node('mail_action',{'action':'label','label':'Finanzen'})))).json()
    test_saved(owner,item);assert enable(owner,item).status_code==200
    now=datetime.now(timezone.utc)
    def tick(offset):
        due(item,now+timedelta(seconds=offset));clock(now+timedelta(seconds=offset))
    tick(0)
    with connection(user['id']) as db:assert not db.execute('SELECT 1 FROM code_block_runs WHERE entry_id=%s AND NOT testing',(item['id'],)).fetchone()
    imap_server['messages']={**imap_server['messages'],11:imap_server['messages'][1].replace(b'MIME sample',b'New Invoice')}
    for i in range(1,6):tick(i)
    with connection(user['id']) as db:
        live=db.execute('SELECT * FROM code_block_runs WHERE entry_id=%s AND NOT testing',(item['id'],)).fetchall()
        assert len(live)==1 and live[0]['state']=='completed',[(r['state'],[v['error'] for v in r['value']['steps']]) for r in live]
        changed=db.execute('SELECT metadata FROM inbox_message_states WHERE account_id=%s AND uid=11',(UUID(cfg['id']),)).fetchone()
        assert changed['metadata']['labels']==['Finanzen']
    tick(7)
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM code_block_runs WHERE entry_id=%s AND NOT testing',(item['id'],)).fetchone()['n']==1


def test_generated_mail_plan_cannot_bind_guessed_accounts():
    from code_proposal_oracle import generated
    source=dict(kind='message',trigger=dict(kind='message',account_id=str(uuid4()),mailbox='INBOX',sample=dict(uid=1,validity='2')))
    result=generated(json.dumps(plan(source,node('mail_action',{'action':'important'}))))
    trigger=json.loads(result['nodes'][0]['config'])['trigger']
    assert trigger['account_id']=='' and 'sample' not in trigger


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_rule_is_same_code_entry_and_can_only_be_activated_after_test(imap_server,monkeypatch,tmp_path):
    owner,user,cfg,row,source=mailbox(monkeypatch,tmp_path)
    serve(imap_server,cfg,row)
    body=dict(id=str(uuid4()),name='Post prüfen',plan=plan(source,node('mail_action',json.dumps({'action':'important'}))))
    response=owner.post('/api/inbox/rules',json=body)
    assert response.status_code==200,response.text
    item=response.json();identity=item['id']
    assert owner.post('/api/inbox/rules',json=body).json()['id']==identity
    assert owner.get('/api/inbox/rules').json()['items'][0]['id']==identity
    assert owner.get('/api/code-library/'+identity).json()['definition']==item['definition']
    preview=owner.post('/api/code-library/'+identity+'/block-preview',json={'revision':item['revision']})
    assert preview.status_code==200,preview.text
    assert 'Wichtig markieren' in preview.json()['labels']
    trigger=owner.get('/api/code-library/'+identity+'/block-trigger').json()
    assert not trigger['enabled']
    denied=owner.patch('/api/code-library/'+identity+'/block-trigger',json=dict(revision=item['revision'],trigger_revision=trigger['revision'],enabled=True))
    assert denied.status_code==409
    other,_=account()
    assert other.get('/api/inbox/rules').json()['items']==[]
    assert other.get('/api/inbox/rules/'+identity).status_code==404
    url,run,_=start(owner,item,True)
    while run['state']=='running':run=advance(owner,url,run)
    assert run['state']=='completed'
    assert row['folder']=='INBOX'
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM inbox_mail_operations').fetchone()
    trigger=owner.get('/api/code-library/'+identity+'/block-trigger').json()
    assert owner.patch('/api/code-library/'+identity+'/block-trigger',json=dict(revision=item['revision'],trigger_revision=trigger['revision'],enabled=True)).status_code==200



def test_rule_mobile_and_desktop_keep_original_code_grants(imap_server,monkeypatch,tmp_path):
    from test_desktop_inbox import connect
    owner,user,cfg,row,source=mailbox(monkeypatch,tmp_path)
    serve(imap_server,cfg,row)
    body=dict(id=str(uuid4()),name='Private rule',plan=plan(source,node('mail_action',{'action':'important'})))
    _,limited=connect(owner,user,['inbox'])
    assert limited.get('/api/inbox/rules').status_code==403
    assert limited.post('/api/inbox/rules',json=body).status_code==403
    device,client=connect(owner,user,['inbox','code','tasks'])
    created=client.post('/api/inbox/rules',json=body)
    assert created.status_code==200,created.text
    identity=created.json()['id']
    assert client.get('/api/inbox/rules').json()['items'][0]['id']==identity
    assert client.get('/api/inbox/rules/'+identity).status_code==200
    assert client.get('/api/code-library/'+identity).status_code==200
    assert client.get('/api/code-library/capabilities').status_code==200
    assert client.get('/api/context/sources').status_code==200
    assert client.post('/api/code-library/'+identity+'/runs',json={}).status_code==403
    with connection() as db:db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    assert client.get('/api/code-library/'+identity).status_code==403



def test_inbox_rule_editor_source_picker_works_like_the_code_app_and_nothing_more(monkeypatch,tmp_path,isolated_database):
    # isolated_database: the Drive storage target configured below is server-wide state.
    """Decision of 18.11.2026: the Inbox rule editor picks sources read-only, under the Code workflow grant.

    The picker lists sources and checks the chosen one (metadata only); it never reads content."""
    from fastapi.testclient import TestClient
    from gateway_app import app
    from test_desktop_inbox import connect
    from test_desktop_app_scopes import app_client
    from test_desktop_code_tool_runs import note
    from test_desktop_code_sources import configure_files, upload, ref
    owner,user,cfg,row,source=mailbox(monkeypatch,tmp_path)
    configure_files(owner,user,monkeypatch,tmp_path)
    refs=[ref(note(owner)),ref(upload(owner,'Lumen Regelquelle.txt',b'LUMEN-RULE-SOURCE'),'file')]
    areas=['inbox','tasks','memory','drive','artifacts']
    _,limited=connect(owner,user,areas)
    assert limited.get('/api/context/sources').status_code==403
    assert limited.post('/api/context/capability',json=refs[0]).status_code==403
    device,inbox=connect(owner,user,areas+['code'])
    code=app_client(TestClient(app,headers={'Authorization':'Bearer '+device['token']}),user,device,'code')
    listed=inbox.get('/api/context/sources')
    assert listed.status_code==200,listed.text
    assert {r['id'] for r in refs}<={item['id'] for item in listed.json()['items']}
    assert code.get('/api/context/sources').json()==listed.json()
    for chosen in refs:
        checked=inbox.post('/api/context/capability',json=chosen)
        assert checked.status_code==200 and checked.json()['supported'],checked.text
        assert code.post('/api/context/capability',json=chosen).json()==checked.json()
        assert code.post('/api/context/preview',json=chosen).status_code==200
        assert inbox.post('/api/context/preview',json=chosen).status_code==403
    assert inbox.get('/api/context/folders/'+str(uuid4())+'/sources?revision=1').status_code==403
    body=dict(id=str(uuid4()),name='Regel mit Datei',plan=plan(source,node('read_file',refs[1]),node('notify')))
    saved=inbox.post('/api/inbox/rules',json=body)
    assert saved.status_code==200,saved.text


def test_mail_reply_remains_a_pending_draft_and_changed_source_stops_effects(imap_server,monkeypatch,tmp_path):
    owner,user,cfg,row,source=mailbox(monkeypatch,tmp_path)
    serve(imap_server,cfg,row)
    item=owner.post('/api/inbox/rules',json=dict(id=str(uuid4()),name='Reply draft',plan=plan(source,node('mail_action',{'action':'reply'})))).json()
    url,run,_=start(owner,item)
    for _ in range(2):run=advance(owner,url,run)
    assert run['state']=='completed',run
    with connection(user['id']) as db:
        drafts=db.execute('SELECT state FROM mail_drafts').fetchall()
        assert drafts and all(r['state']=='pending' for r in drafts)
    url,run,_=start(owner,item)
    row['body']='Changed externally after this run started'
    serve(imap_server,cfg,row)
    run=advance(owner,url,run)
    assert run['state']=='failed'
    with connection(user['id']) as db:assert len(db.execute('SELECT id FROM mail_drafts').fetchall())==len(drafts)
