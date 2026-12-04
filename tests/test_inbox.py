from email.message import EmailMessage
from email.policy import SMTP
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pytest
import service_keys
from database import connection
from paired_mcp import token_user
from paired_mcp import caller, lumen_inbox_accounts, lumen_inbox_draft, lumen_inbox_folders
from test_auth import account

SECRET = "synthetic-mail-secret-719"


def allowed_target(body):
    """Synthetic hosts do not resolve; the native admin allow-list route has its own DNS contract."""
    import httpx
    from fastapi.encoders import jsonable_encoder

    with connection() as db:
        row = db.execute(
            "INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,%s,%s,%s,%s) "
            "ON CONFLICT(host,port,protocol,tls) DO UPDATE SET revoked=false RETURNING *",
            (uuid4(), body["host"].lower().rstrip("."), body["port"], body["protocol"], body.get("tls", "ssl")),
        ).fetchone()
    return httpx.Response(200, json=jsonable_encoder(row), request=httpx.Request("POST", "http://testserver/api/inbox/targets"))


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    from service_keys import service_cipher

    service_cipher()  # The native owner only reads an existing service key.
    owner, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    target_ids = {}
    for protocol, port in [("imap", 993), ("smtp", 465)]:
        target_ids[protocol] = allowed_target(dict(host=uuid4().hex + ".mail.test", port=port, protocol=protocol)).json()["id"]
    cfg = dict(
        id=str(uuid4()),
        title="Synthetic inbox",
        address="owner@example.test",
        username="synthetic-user",
        password=SECRET,
        imap_target=target_ids["imap"],
        smtp_target=target_ids["smtp"],
        store_credentials=True,
    )
    created = owner.post("/api/inbox/accounts", json=cfg)
    assert created.status_code == 200, created.text
    assert SECRET not in created.text and "synthetic-user" not in created.text
    return owner, user, cfg


def point_target(identity, host, port, tls):
    """Point the synthetic mail target at a local test server. The system hands the port of a closed server out
    again while the rows of earlier scenarios stay in the shared database: such a row gives up the address."""
    with connection() as db:
        db.execute(
            "UPDATE mail_targets old SET host=old.id::text||'.closed.test' FROM mail_targets new WHERE new.id=%s "
            "AND old.id<>new.id AND old.protocol=new.protocol AND (old.host,old.port,old.tls)=(%s,%s,%s)",
            (identity, host, port, tls),
        )
        db.execute("UPDATE mail_targets SET host=%s,port=%s,tls=%s WHERE id=%s", (host, port, tls, identity))


def test_exact_draft_single_approval_and_interrupted_state(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["reader@example.test"],
        subject="Exact subject",
        body="Exact body",
    )
    response = owner.post("/api/inbox/drafts", json=body)
    assert response.status_code == 200 and response.json()["state"] == "pending"
    assert owner.post("/api/inbox/drafts", json=body).status_code == 200
    assert owner.post("/api/inbox/drafts", json={**body, "body": "Altered"}).status_code == 409
    assert (
        owner.post(
            "/api/inbox/drafts", json={**body, "subject": "Bad\r\nBcc: other@example.test"}
        ).status_code
        == 422
    )
    assert (
        owner.post("/api/inbox/drafts", json={**body, "recipients": ["bad\r\n@example.test"]}).status_code
        == 422
    )
    path = "/api/inbox/drafts/" + body["id"] + "/approve"
    assert other.post(path, json={"revision": 1}).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: owner.post(path, json={"revision": 1}).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    pending = owner.post("/api/inbox/drafts", json={**body, "id": str(uuid4())}).json()
    with connection() as db:
        db.execute(
            "UPDATE mail_drafts SET state='sending',started=now()-interval '5 minutes' WHERE id=%s",
            (pending["id"],),
        )
    rows = owner.get("/api/inbox/drafts").json()
    assert next(r for r in rows if r["id"] == pending["id"])["state"] == "uncertain"










pytestmark = pytest.mark.usefixtures("isolated_database")
