import json
from uuid import UUID, uuid4
from database import connection
from server import mail_transport  # MANUAL
from test_auth import account
from test_inbox import setup
from code_plans import node, plan
from test_code_runtime_v3 import start, advance
from test_rust_mail_folders import imap_server as imap_server


def mailbox(monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    row=dict(uid=10,validity='11',folder='INBOX',subject='Offerte',sender='Mara <mara@example.test>',to='alex@example.test',sent='',body='Bitte prüfen.',attachments=[])
    def inbox(*args):
        return dict(row) if args[3] else dict(messages=[{k:v for k,v in row.items() if k not in ('body','attachments')}],validity='11',before=None)
    monkeypatch.setattr(mail_transport,'inbox',inbox)
    source=dict(kind='message',text='',trigger=dict(kind='message',account_id=cfg['id'],mailbox='INBOX',sender='',sample=dict(uid=10,validity='11')))
    return owner,user,cfg,row,source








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
