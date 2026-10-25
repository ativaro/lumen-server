"""Only trusted API/worker callers receive the private runtime capability."""
import os
from contextlib import contextmanager
from urllib.parse import quote
import httpx
from fastapi import HTTPException


def endpoint(owner, identity, path):
    return '/projects/' + quote(str(owner), safe='') + '/' + quote(str(identity), safe='') + '/' + path


@contextmanager
def client():
    token = os.environ.get('LUMEN_CODE_RUNTIME_TOKEN', '')
    if len(token) < 32:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.')
    with httpx.Client(base_url='http://127.0.0.1:8033', headers={'Authorization': 'Bearer ' + token}, timeout=None) as value:
        yield value


def request(owner, identity, method, path, value=None):
    try:
        with client() as http:
            headers = {}
            if path != 'create':
                from .db import connection
                with connection(owner) as db:
                    project = db.execute('SELECT head FROM code_native_projects WHERE entry_id=%s', (identity,)).fetchone()
                if not project:
                    raise HTTPException(409, 'Bitte zuerst einen Projektordner anlegen oder importieren.')
                headers['X-Lumen-Code-Head'] = project['head']
            response = http.request(method, endpoint(owner, identity, path), json=value, headers=headers)
            if not response.is_success:
                detail = response.json().get('detail', 'Der Projektvorgang wurde nicht abgeschlossen.')
                raise HTTPException(response.status_code, detail)
            return response.json() if response.content else None
    except httpx.HTTPError:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist nicht erreichbar.') from None
