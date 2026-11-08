"""The existing private address book contract through the native HTTP owner."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest
from starlette.testclient import TestClient

import test_inbox_contacts as cases
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_inbox_tasks import inbox_target as inbox_target

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def native_contacts(rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url).startswith(("/api/inbox/contacts", "/api/inbox/recipients")):
            headers = httpx.Headers(client.headers)
            if cookie := client.cookies.get("lumen_session"):
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            return rust_server.request(method, url, headers=headers, **{
                k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")
            })
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)
    return original


def test_existing_contact_lifecycle(native_contacts):
    cases.test_contacts_are_sorted_and_trashed_without_losing_content()


def test_existing_contact_pagination(native_contacts):
    cases.test_contact_pagination_keeps_name_order_and_private_cursor()


def test_existing_phone_only_and_stored_payload(native_contacts):
    cases.test_phone_only_contact_and_legacy_payload_are_supported()


def test_existing_paired_grant_revocation(native_contacts, monkeypatch, tmp_path):
    cases.test_paired_inbox_contact_read_write_and_restore(monkeypatch, tmp_path)


def test_native_contact_keeps_the_complete_valid_note(rust_server):
    owner, _ = account()
    body = {**cases.person(), "note": "\x01" * 12000}
    path = "/api/inbox/contacts"
    result = rust_server.post(path, headers=auth(owner), json=body)
    assert result.status_code == 200 and result.json()["note"] == body["note"], result.text
    assert rust_server.post(path, headers=auth(owner), json={**body, "id": str(uuid4()), "note": body["note"] + "x"}).status_code == 422


def test_native_contacts_keep_validation_revision_and_identity(rust_server):
    owner, _ = account()
    stranger, _ = account()
    path = "/api/inbox/contacts"
    body = {**cases.person("  Zoë 👋  "), "note": "  Notes\n  "}
    response = rust_server.post(path, headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["name"] == "Zoë 👋" and row["note"] == "Notes"
    assert rust_server.post(path, headers=auth(owner), json=body).json() == row
    url = path + "/" + body["id"]
    assert rust_server.get(url, headers=auth(stranger)).status_code == 404
    assert rust_server.put(url, headers=auth(owner), json={**row, "id": str(uuid4())}).status_code == 422
    for extra in ({"name": " "}, {"name": "x" * 201}, {"phone": "\0"}, {"email": "X <x@example.test>"}, {"owner_id": str(uuid4())}):
        assert rust_server.post(path, headers=auth(owner), json={**body, **extra, "id": str(uuid4())}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: rust_server.put(url, headers=auth(owner), json={**row, "name": name}), ("One", "Two")))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert rust_server.post(path, headers={**auth(owner), "X-Lumen-CSRF": ""}, json={**body, "id": str(uuid4())}).status_code == 403
    assert rust_server.get(path, headers=auth(owner), params={"search": "x" * 301}).status_code == 422


def test_existing_recipient_privacy(native_contacts, inbox_target, monkeypatch, tmp_path):
    from test_inbox_inputs import test_recipient_suggestions_merge_contacts_and_senders_privately

    test_recipient_suggestions_merge_contacts_and_senders_privately(inbox_target, monkeypatch, tmp_path)


def test_existing_groups_and_ranking(native_contacts, monkeypatch, tmp_path):
    from test_inbox_organization import (
        test_recipient_groups_validate_and_do_not_leak_private_addresses,
        test_suggestions_rank_frequent_accepted_recipients_without_exposing_them_to_others,
    )

    test_recipient_groups_validate_and_do_not_leak_private_addresses()
    test_suggestions_rank_frequent_accepted_recipients_without_exposing_them_to_others(monkeypatch, tmp_path)


def test_existing_discovered_headers(native_contacts, monkeypatch, tmp_path, isolated_database):
    from test_inbox_provider_contacts import test_discovered_mail_correspondents_use_current_private_headers_without_creating_contacts

    test_discovered_mail_correspondents_use_current_private_headers_without_creating_contacts(monkeypatch, tmp_path, isolated_database)


def test_suggestions_match_existing_reader_for_rfc_addresses(native_contacts, monkeypatch, tmp_path):
    from server.db import connection
    from server.inbox_messages import remember_result
    from test_inbox import setup

    owner, user, cfg = setup(monkeypatch, tmp_path)
    for name, email in (("Zoë Winter", "zoe@example.test"), ("Mara, Example", "mara@example.test")):
        assert owner.post("/api/inbox/contacts", json=cases.person(name, email)).status_code == 200
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(db, mail, user, {"messages": [
            {"uid": 1, "validity": "1", "sender": '"Mara, Example" <MARA@example.test>'},
            {"uid": 2, "validity": "1", "sender": 'Team: Lea <lea@example.test>, Bob <bob@example.test>;'},
            {"uid": 3, "validity": "1", "sender": "Unknown <broken>"},
        ]})
    for path in ("/api/inbox/recipients", "/api/inbox/contacts/discovered"):
        for query in ("", "mara", "zoë", "lea", "%", "_", "nobody"):
            assert owner.get(path, params={"query": query}).json() == native_contacts(owner, "GET", path, params={"query": query}).json()
