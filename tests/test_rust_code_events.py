"""Code event authority uses real saved examples and native source readers."""
import json
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from code_plans import node,plan
from test_code_runtime_v3 import entry,start,advance
from test_calendar_sharing import event_body


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def event_account(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    origin='https://192.0.2.71'
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS',origin)
    owner,user=account()
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')",(origin,user['id']))
    service=owner.post('/api/services/mcp',json={'id':str(uuid4()),'revision':0,'title':'Synthetic task service','url':origin+'/mcp','headers':{},'allow_tools':True})
    service.raise_for_status()
    return owner,user,service.json()


