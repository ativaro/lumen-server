"""Cached references obey sync tombstones and remain isolated without reading credentials."""
from uuid import uuid4
import pytest
from fastapi import HTTPException

from psycopg.types.json import Jsonb

from database import connection
from server.inbox_messages import remember_result  # MANUAL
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
        remember_result(db,row,user,{'messages':messages})
    return owner,user,cfg,native,messages












