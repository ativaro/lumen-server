"""Source attachments cross real IMAP TLS into the native encrypted draft store."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4
import pytest

from test_rust_api import auth, rust_server as rust_server
from test_rust_inbox_download import attachment
from test_rust_mail_folders import mailbox, imap_server as imap_server
from test_inbox_tasks import inbox_target as inbox_target
from test_inbox_inputs import processing_area as processing_area
from test_auth import account
from test_desktop_inbox import connect
from database import connection


def prepared(request, imap_server, monkeypatch, tmp_path):
    Path(os.environ['LUMEN_DATA']).mkdir(parents=True, exist_ok=True)
    raw = b"Original private attachment\x00" * 80
    attachment(imap_server, raw, name="Original.bin")
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = request.getfixturevalue("rust_server")
    source = native.get(
        "/api/inbox/accounts/" + cfg["id"] + "/messages/1", headers=auth(owner), params={"validity": 7}
    )
    source.raise_for_status()
    draft = owner.post(
        "/api/inbox/drafts",
        json={"id": str(uuid4()), "account_id": cfg["id"], "source_id": source.json()["reference_id"]},
    )
    draft.raise_for_status()
    return owner, user, cfg, source.json(), draft.json(), native, raw


def test_native_forward_part_and_retry(inbox_target, imap_server, request, monkeypatch, tmp_path):
    owner, user, cfg, source, draft, native, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    path = "/api/inbox/drafts/" + draft["id"] + "/source-attachments/0"
    payload = {"source_id": source["reference_id"], "revision": 1, "operation_id": str(uuid4())}
    result = native.post(path, headers=auth(owner), json=payload)
    assert result.status_code == 200, result.text
    value = result.json()
    assert value["revision"] == 2 and value["attachments"][0]["name"] == "Original.bin"
    downloaded = owner.get(
        "/api/inbox/drafts/" + draft["id"] + "/attachments/" + value["attachments"][0]["id"]
    )
    assert downloaded.content == raw
    reads = len(imap_server["parts_read"])
    assert native.post(path, headers=auth(owner), json=payload).json() == value
    assert len(imap_server["parts_read"]) == reads
    assert (
        native.post(path, headers=auth(owner), json={**payload, "source_id": str(uuid4())}).status_code == 409
    )
    assert native.post(path.rsplit("/", 1)[0] + "/1000", headers=auth(owner), json=payload).status_code == 404


def test_source_moved_during_download_is_not_published(
    inbox_target, imap_server, request, monkeypatch, tmp_path
):
    owner, user, cfg, source, draft, native, raw = prepared(request, imap_server, monkeypatch, tmp_path)

    def moved(_):
        with connection(user["id"]) as db:
            db.execute("UPDATE inbox_message_states SET uid=2 WHERE id=%s", (source["reference_id"],))

    imap_server["on_part"] = moved
    path = "/api/inbox/drafts/" + draft["id"] + "/source-attachments/0"
    payload = {"source_id": source["reference_id"], "revision": 1, "operation_id": str(uuid4())}
    result = native.post(path, headers=auth(owner), json=payload)
    assert result.status_code == 409, result.text
    assert owner.get("/api/inbox/drafts/" + draft["id"]).json()["attachments"] == []


@pytest.mark.parametrize('target', ['drive', 'reader', 'project'])
def test_native_incoming_file_copy_retains_bytes_and_receipt(
    inbox_target, imap_server, request, monkeypatch, tmp_path, target
):
    owner, user, _, source, _, native, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    body = dict(operation_id=str(uuid4()), target=target)
    if target == 'project':
        project = owner.post('/api/project-collections', json=dict(id=str(uuid4()), title='Mail material')).json()
        body.update(project_id=project['id'], project_revision=project['revision'])
    path = f"/api/inbox/messages/{source['reference_id']}/attachments/0/copy"
    result = native.post(path, headers=auth(owner), json=body)
    assert result.status_code == 200, result.text
    value = result.json()
    assert value['source_id'] == source['reference_id'] and value['mode'] == 'copy'
    assert ('app=reader' if target == 'reader' else 'app=files') in value['url']
    assert owner.get('/api/files/' + value['id'] + '/content').content == raw
    assert owner.get('/api/files/' + value['id']).json()['inbox_source'] == source['reference_id']
    reads = len(imap_server['parts_read'])
    assert native.post(path, headers=auth(owner), json=body).json() == value
    assert owner.post(path, json=body).json() == value
    assert len(imap_server['parts_read']) == reads
    foreign, _ = account()
    assert native.post(path, headers=auth(foreign), json=body).status_code == 404
    if target == 'project':
        with connection(user['id']) as db:
            assert db.execute("SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='file' AND resource_id=%s",
                              (project['id'], value['id'])).fetchone()
            assert db.execute('SELECT revision FROM project_collections WHERE id=%s', (project['id'],)).fetchone()['revision'] == project['revision'] + 1


@pytest.mark.parametrize('change', ['source', 'project', 'device'])
def test_native_file_copy_rechecks_source_project_and_device(
    inbox_target, imap_server, request, monkeypatch, tmp_path, change
):
    owner, user, _, source, _, native, _ = prepared(request, imap_server, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ['inbox','drive','projects'])
    project = owner.post('/api/project-collections', json=dict(id=str(uuid4()), title='Selected project')).json()
    body = dict(operation_id=str(uuid4()), target='project', project_id=project['id'], project_revision=project['revision'])
    def changed(_):
        with connection() as db:
            if change == 'source':
                db.execute('UPDATE inbox_message_states SET uid=2 WHERE id=%s', (source['reference_id'],))
            elif change == 'project':
                db.execute('UPDATE project_collections SET revision=revision+1 WHERE id=%s', (project['id'],))
            else:
                db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'drive'),permissions_revision=permissions_revision+1 WHERE id=%s", (device['id'],))
    imap_server['on_part'] = changed
    path = f"/api/inbox/messages/{source['reference_id']}/attachments/0/copy"
    result = native.post(path, headers=auth(desktop), json=body)
    assert result.status_code in (403, 409), result.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 0
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n'] == 0


@pytest.mark.parametrize("mode", ["reply", "reply_all", "forward"])
def test_native_compose_preserves_recipients_signature_and_original(
    inbox_target, imap_server, request, monkeypatch, tmp_path, mode
):
    from psycopg.types.json import Jsonb
    from test_rust_mail_body import mixed

    mixed(imap_server)
    imap_server["messages"][1] = (
        b"From: Sender <sender@example.test>\r\nReply-To: Reply <reply@example.test>\r\nTo: owner@example.test, Copy <copy@example.test>\r\nCc: Reply <reply@example.test>, copy@example.test, cc@example.test\r\nSubject: Test original\r\n\r\n"
    )
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_accounts SET preferences=%s WHERE id=%s",
            (Jsonb({"signature": "Grüsse\nLumen"}), cfg["id"]),
        )
    native = request.getfixturevalue("rust_server")
    source = native.get(
        "/api/inbox/accounts/" + cfg["id"] + "/messages/1", headers=auth(owner), params={"validity": 7}
    ).json()
    path = "/api/inbox/messages/" + source["reference_id"] + "/compose"
    response = native.get(path, headers=auth(owner), params={"mode": mode})
    assert response.status_code == 200, response.text
    value = response.json()
    expected = owner.get(path, params={"mode": mode})
    assert expected.status_code == 200, expected.text
    expected = expected.json()
    assert value.pop("id") != expected.pop("id")
    assert value == expected
    assert value["body"] == "\n\nGrüsse\nLumen"
    if mode == "reply_all":
        assert value["recipients"] == ["reply@example.test"] and value["cc"] == [
            "copy@example.test",
            "cc@example.test",
        ]
    if mode == "forward":
        assert value["source_attachments"][0]["name"] == "report.pdf" and value["forwarded"]["body"]
    assert owner.get("/api/inbox/drafts").json() == []


@pytest.mark.parametrize('route', ['action', 'copy'])
def test_two_mailboxes_that_do_not_answer_keep_nobody_from_saving(
    inbox_target, imap_server, request, monkeypatch, tmp_path, route
):
    owner, user, cfg, _, _, native, _ = prepared(request, imap_server, monkeypatch, tmp_path)
    imap_server['allow_write'] = True
    stuck = []
    for _ in range(2):
        person, _ = account()
        body = {**cfg, 'id': str(uuid4())}
        person.post('/api/inbox/accounts', json=body).raise_for_status()
        found = native.get('/api/inbox/accounts/' + body['id'] + '/messages/1', headers=auth(person), params={'validity': 7})
        found.raise_for_status()
        stuck.append((person, found.json()))

    def ask(person, mail):
        if route == 'copy':
            path = f"/api/inbox/messages/{mail['reference_id']}/attachments/0/copy"
            body = dict(operation_id=str(uuid4()), target='drive')
        else:
            path = '/api/inbox/messages/actions'
            message = dict(id=mail['reference_id'], revision=mail['reference_revision'])
            body = dict(operation_id=str(uuid4()), action='read', messages=[message])
        return native.post(path, headers=auth(person), json=body, timeout=60)

    third, _ = account()
    signed_in = imap_server['verbs'].count(b'LOGIN')
    imap_server['login_delay'] = 6
    with ThreadPoolExecutor(max_workers=2) as pool:
        waiting = [pool.submit(ask, person, mail) for person, mail in stuck]
        deadline = time.monotonic() + 20
        while imap_server['verbs'].count(b'LOGIN') < signed_in + 2 and time.monotonic() < deadline:
            time.sleep(.05)
        began = time.monotonic()
        saved = native.patch('/api/inbox/preferences/calendar', headers=auth(third), json={})
        assert saved.status_code == 200 and time.monotonic() - began < 1, saved.text
        imap_server['login_delay'] = 0
        assert [f.result().status_code for f in waiting] == [200, 200], [f.result().text for f in waiting]
