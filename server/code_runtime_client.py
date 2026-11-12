"""Only trusted API/worker callers receive the private runtime capability."""
import logging
import os
import psycopg
from .code_runtime_auth import token as runtime_token
from contextlib import contextmanager
from urllib.parse import quote
import httpx
from fastapi import HTTPException


def endpoint(owner, identity, path):
    return '/projects/' + quote(str(owner), safe='') + '/' + quote(str(identity), safe='') + '/' + path


@contextmanager
def client():
    token = runtime_token()
    if len(token) < 32:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.')
    with httpx.Client(base_url=os.getenv('LUMEN_CODE_RUNTIME_URL', 'http://127.0.0.1:8033'), headers={'Authorization': 'Bearer ' + token}, timeout=None) as value:
        yield value


def request(owner, identity, method, path, value=None):
    try:
        with client() as http:
            headers = {}
            if path not in ('create','cancel-git','execution','execution-check'):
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


def reconcile():
    if len(runtime_token()) < 32:
        return
    from .db import connection
    try:
        with connection() as db:
            rows = db.execute('''SELECT p.owner_id,p.entry_id FROM code_native_projects p
                JOIN code_library e ON e.id=p.entry_id JOIN users u ON u.id=p.owner_id
                WHERE e.archived OR NOT u.active FOR SHARE OF e,u''').fetchall()
            if rows:
                with client() as http:
                    http.post('/reconcile', json={'stop': [[str(row['owner_id']),str(row['entry_id'])] for row in rows]}, timeout=10).raise_for_status()
    except (httpx.HTTPError, psycopg.Error) as error:
        logging.getLogger('lumen.code.runtime').warning('Runtime cleanup unavailable: %s', type(error).__name__)
