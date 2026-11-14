from uuid import uuid5
from psycopg.types.json import Jsonb
"""Cached references obey sync tombstones and remain isolated without reading credentials."""
from uuid import uuid4
import pytest
from fastapi import HTTPException

from psycopg.types.json import Jsonb

from database import connection
from test_auth import account
from test_inbox import setup
from test_rust_api import rust_server as rust_server, auth
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


def seed(request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    messages = [dict(uid=n,validity='1',folder='INBOX',subject=f'Mail {n}',sender='sender@example.test',favorite=n==1) for n in (1,2)]
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM mail_accounts WHERE id=%s',(cfg['id'],)).fetchone()
        for item in messages:
            # The state row a native header read leaves for each message (identity from folder, validity, UID).
            identity=uuid5(row['id'],item['folder']+':'+str(item['validity'])+':'+str(item['uid']))
            db.execute("""INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(identity,user['id'],row['id'],item['folder'],int(item['validity']),
                item['uid'],Jsonb({'subject':item['subject'],'sender':item['sender']}),item['favorite']))
    return owner,user,cfg,native,messages












