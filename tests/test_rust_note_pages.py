"""Full Notes pages must remain bounded when independent users read maximum-size notes."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import json
import socket
import hashlib

import httpx
import pytest

from server.db import connection
from test_account_sync import share
from test_auth import account
from test_rust_api import rust_server as rust_server, auth


@pytest.mark.parametrize("endpoint",["/api/notes/trash","/api/documents"])
def test_native_full_note_pages_bound_memory(rust_server, record_testsuite_property, endpoint):
    clients = []
    for _ in range(6):
        owner, user = account()
        clients.append(auth(owner))
        with connection() as db:
            db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,deleted)
                SELECT gen_random_uuid(),%s,%s,'note','Large page',repeat('🙂',200000),'Stress/'||n||'.md',%s
                FROM generate_series(1,100) n""", (user['data_owner'],user['id'],endpoint.endswith('/trash')))
    barrier = Barrier(len(clients))
    def read(headers, simultaneous=True):
        if simultaneous:
            barrier.wait(timeout=5)
        with rust_server.stream('GET',endpoint,headers=headers,timeout=30) as response:
            if response.status_code == 503:
                assert response.headers['retry-after'] == '1'
                response.read()
                return 503,0
            assert response.status_code == 200
            size = sum(len(chunk) for chunk in response.iter_bytes())
            assert size >= 80_000_000
            return 200,size
    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        responses = list(pool.map(read,clients))
    assert any(status == 200 for status,_ in responses)
    for headers,(status,_) in zip(clients,responses):
        if status == 503:
            assert read(headers,False)[0] == 200
    status = Path('/proc/'+str(rust_server.rust_pid())+'/status').read_text()
    peak = int(next(line.split()[1] for line in status.splitlines() if line.startswith('VmHWM:')))*1024
    record_testsuite_property('native_notes_maximum_pages',json.dumps({'users':6,'notes_per_user':100,'characters_per_note':200000,'maximum_response_bytes':max(size for _,size in responses),'native_process_peak_rss_bytes':peak,'statuses':[s for s,_ in responses],'endpoint':endpoint,'scope':'local Linux process, not installed container/cgroup or HTTPS'}))
    assert peak < 512*1024*1024, peak


def large_notes(user, data_owner=None):
    with connection() as db:
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,deleted)
            SELECT gen_random_uuid(),%s,%s,'note','Large page',repeat('🙂',200000),'Stress/'||n||'.md',true
            FROM generate_series(1,20) n""", (data_owner or user['data_owner'],user['id']))


def test_native_note_page_disconnect_releases_admission_and_database(rust_server):
    owner, user = account()
    other, _ = account()
    large_notes(user)
    peer = socket.socket()
    peer.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,1024)
    peer.settimeout(5)
    peer.connect((rust_server.base_url.host,rust_server.base_url.port))
    try:
        lines = ['GET /api/notes/trash HTTP/1.1','Host: testserver','Connection: close']+[k+': '+v for k,v in auth(owner).items()]
        peer.sendall(('\r\n'.join(lines)+'\r\n\r\n').encode())
        headers = b''
        while not headers.endswith(b'\r\n\r\n'):
            chunk = peer.recv(1)
            assert chunk, 'Connection closed before response headers'
            headers += chunk
            assert len(headers)<8192
        assert headers.startswith(b'HTTP/1.1 200')
        blocked = rust_server.get('/api/notes/trash',headers=auth(other),timeout=4)
        assert blocked.status_code == 503
        with connection() as db:
            db.execute("SET LOCAL statement_timeout='300ms'")
            db.execute('DELETE FROM sessions WHERE token_hash=%s',(hashlib.sha256(owner.cookies.get('lumen_session').encode()).hexdigest(),))
    finally:
        peer.close()
    assert rust_server.get('/api/notes/trash',headers=auth(other),timeout=4).json() == []


def test_native_note_page_membership_revoke_stops_remaining_bytes(rust_server):
    owner, user = account()
    reader, person = account()
    shared = share(user,person,'reader')
    large_notes(user,shared)
    with rust_server.stream('GET','/api/notes/trash',headers=auth(reader),timeout=10) as response:
        assert response.status_code == 200
        length = int(response.headers['content-length'])
        chunks = response.iter_bytes(65536)
        received = len(next(chunks))
        with connection() as db:
            db.execute("SET LOCAL statement_timeout='300ms'")
            db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
        with pytest.raises(httpx.RemoteProtocolError):
            for chunk in chunks:
                received += len(chunk)
        assert received < length
    assert rust_server.get('/api/notes/trash',headers=auth(reader)).json() == []
