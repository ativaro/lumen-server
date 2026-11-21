"""A mail lists what was made from it and which rule ran for it, for its owner only."""
from uuid import uuid4

from psycopg.types.json import Jsonb
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_inbox_handoffs import prepared
from test_rust_inbox_rules import rule
from test_rust_mail_folders import imap_server as imap_server


def test_links_show_handoffs_and_real_rule_runs_of_this_mail(imap_server,request,monkeypatch,tmp_path):
    owner,user,_,native,source=prepared(request,imap_server,monkeypatch,tmp_path)
    path='/api/inbox/messages/'+source['reference_id']
    empty=native.get(path+'/links',headers=auth(owner))
    assert empty.status_code==200,empty.text
    assert empty.json()=={'items':[]}
    note=native.post(path+'/handoff',headers=auth(owner),json=dict(operation_id=str(uuid4()),target='note'))
    assert note.status_code==200,note.text
    entry=native.post('/api/inbox/rules',headers=auth(owner),json=rule())
    assert entry.status_code==200,entry.text
    real,test,other=uuid4(),uuid4(),uuid4()
    with connection(user['id']) as db:
        for run,testing,message in ((real,False,source['reference_id']),(test,True,source['reference_id']),(other,False,str(uuid4()))):
            db.execute("INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,idempotency_key,testing,state,value) VALUES(%s,%s,%s,1,%s,%s,'completed',%s)",
                (run,user['id'],entry.json()['id'],'trigger:'+run.hex[:20],testing,Jsonb({'remote_proof':{'message_id':message}})))
    items=native.get(path+'/links',headers=auth(owner)).json()['items']
    assert items==[
        {'kind':'note','id':note.json()['id'],'url':note.json()['url']},
        {'kind':'rule','id':entry.json()['id'],'title':'Post prüfen','state':'completed','run':str(real)},
    ]
    foreign,_=account()
    assert native.get(path+'/links',headers=auth(foreign)).status_code==404
    assert native.get('/api/inbox/messages/'+str(uuid4())+'/links',headers=auth(owner)).status_code==404
