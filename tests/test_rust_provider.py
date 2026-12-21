"""Native provider settings preserve explicit provider choices and encrypted keys."""

from pathlib import Path

import pytest

import service_keys as engine
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


def allow(user, origin="https://model.test"):
    with connection() as db:
        db.execute(
            "INSERT INTO service_origins(origin,purpose,approved_by) VALUES(%s,'provider',%s) ON CONFLICT DO NOTHING",
            (origin, user["id"]),
        )


def test_native_provider_read_and_encrypted_update(rust_server):
    owner, user = account()
    other, _ = account()
    allow(user)
    assert rust_server.get("/api/provider", headers=auth(owner)).json() == owner.get("/api/provider").json()
    body = dict(
        provider="custom-provider",
        base_url="https://model.test/v1",
        api_key="synthetic-private-key",
        model="chosen-model",
    )
    result = rust_server.post("/api/provider", json=body, headers=auth(owner))
    assert result.status_code == 200, result.text
    stored = engine.load_config(user["id"])
    assert stored == {**body, "model": "custom-provider/chosen-model"}
    assert rust_server.get("/api/provider", headers=auth(owner)).json() == owner.get("/api/provider").json()
    assert "synthetic-private-key" not in rust_server.get("/api/provider", headers=auth(owner)).text
    assert not rust_server.get("/api/provider", headers=auth(other)).json()["configured"]
    with connection() as db:
        raw = db.execute("SELECT config_cipher FROM providers WHERE user_id=%s", (user["id"],)).fetchone()[
            "config_cipher"
        ]
        assert "synthetic-private-key" not in raw and "chosen-model" not in raw


def test_native_provider_retain_clear_and_change_secret(rust_server):
    owner, user = account()
    allow(user)
    initial = dict(
        provider="custom", base_url="https://model.test/v1", api_key="private-test-value", model="custom/a"
    )
    engine.store_provider(user["id"], initial)
    for body, secret in [
        (dict(provider="custom", base_url="https://model.test/v1/", model="b"), initial["api_key"]),
        (dict(provider="custom", base_url="https://model.test/v1", model="c", clear_key=True), ""),
        (dict(provider="another", model="d"), ""),
    ]:
        response = rust_server.post("/api/provider", json=body, headers=auth(owner))
        assert response.status_code == 200, response.text
        assert engine.load_config(user["id"])["api_key"] == secret


def test_native_provider_keeps_independent_image_choice(rust_server):
    owner, user = account()
    allow(user)
    vision = dict(
        provider="image-provider", model="image-provider/model", base_url="", api_key="private-image-key"
    )
    engine.store_provider(user["id"], dict(provider="first", model="first/one", vision=vision))
    # store_provider deliberately preserves an existing image setting; install the fixture as the image endpoint does.
    with connection() as db:
        import json

        db.execute(
            "UPDATE providers SET config_cipher=%s WHERE user_id=%s",
            (
                engine.cipher()
                .encrypt(json.dumps(dict(provider="first", model="first/one", vision=vision)).encode())
                .decode(),
                user["id"],
            ),
        )
    response = rust_server.post(
        "/api/provider", json=dict(provider="second", model="two", api_key="second-key"), headers=auth(owner)
    )
    assert response.status_code == 200, response.text
    assert engine.load_config(user["id"])["vision"] == vision
    assert rust_server.get("/api/provider", headers=auth(owner)).json() == owner.get("/api/provider").json()


@pytest.mark.parametrize(
    "body,status",
    [
        ({"provider": "invalid/provider"}, 422),
        ({"provider": "custom", "base_url": "http://model.test/v1", "model": "a"}, 400),
        ({"provider": "custom", "base_url": "https://unapproved.test/v1", "model": "a"}, 400),
        ({"provider": "custom", "base_url": "https://model.test/v1?secret=a", "model": "a"}, 400),
        ({"provider": "custom", "base_url": "https://a:b@model.test/v1", "model": "a"}, 400),
        ({"provider": "custom", "base_url": "https://model.test/v1"}, 400),
        ({"provider": "opencode"}, 400),
        ({"provider": "opencode", "api_key": "public"}, 400),
        ({"provider": "custom", "model": "x" * 201}, 422),
    ],
)
def test_native_provider_rejects_invalid_and_keeps_saved(rust_server, body, status):
    owner, user = account()
    allow(user)
    saved = dict(provider="existing", api_key="keep-me", base_url="", model="existing/model")
    engine.store_provider(user["id"], saved)
    response = rust_server.post("/api/provider", json=body, headers=auth(owner))
    assert response.status_code == status, response.text
    assert engine.load_config(user["id"]) == saved


def test_native_provider_changes_require_browser_and_csrf(rust_server):
    from test_mobile_scopes import paired_mobile

    owner, user, mobile, _ = paired_mobile()
    assert rust_server.get("/api/provider", headers=auth(mobile)).status_code == 403
    assert (
        rust_server.post("/api/provider", headers=auth(mobile), json=dict(provider="custom")).status_code
        == 403
    )
    assert rust_server.get("/api/provider").status_code == 401
    assert (
        rust_server.post(
            "/api/provider", headers={"Cookie": auth(owner)["Cookie"]}, json=dict(provider="custom")
        ).status_code
        == 403
    )




LOCAL = "http://10.0.0.5:11434"
NOT_APPROVED = "Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben."


def test_native_provider_takes_an_http_address_only_where_that_address_is_approved(rust_server):
    owner, user = account()
    allow(user, LOCAL)
    allow(user, "https://model.test")
    engine.store_provider(user["id"], dict(provider="local", model="local/old", base_url="", api_key=""))
    body = dict(provider="local", base_url=LOCAL + "/v1", model="llama")
    assert rust_server.post("/api/provider", json=body, headers=auth(owner)).status_code == 200
    assert engine.load_config(user["id"]) == {**body, "api_key": "", "model": "local/llama"}
    assert rust_server.get("/api/provider", headers=auth(owner)).json()["base_url"] == LOCAL + "/v1"
    saved = engine.load_config(user["id"])
    # Another address, and the scheme of an approved one: not approved. The person is told who approves.
    for address in ("http://10.0.0.6:11434/v1", "http://model.test/v1", "http://10.0.0.5/v1"):
        response = rust_server.post("/api/provider", json={**body, "base_url": address}, headers=auth(owner))
        assert response.status_code == 400 and response.json()["detail"] == NOT_APPROVED, address
    assert engine.load_config(user["id"]) == saved


@pytest.mark.parametrize("address", ["ftp://10.0.0.5/v1", "http://u:p@10.0.0.5:11434/v1", "http://10.0.0.5:11434/v1?x=1", "http://10.0.0.5:11434/v1#x", "http:\\\\10.0.0.5", "model.test/v1"])
def test_native_provider_names_the_usable_address_forms(rust_server, address):
    owner, user = account()
    allow(user, LOCAL)
    response = rust_server.post("/api/provider", json=dict(provider="local", base_url=address, model="llama"), headers=auth(owner))
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail.startswith("Bitte eine Adresse wie https://") and "http://-Adresse" in detail and "Serververwaltung" in detail
    assert engine.load_config(user["id"]) == {}


def test_native_provider_withdrawal_of_an_http_address_blocks_the_saved_connection(rust_server):
    owner, user = account()
    allow(user, LOCAL)
    engine.store_provider(user["id"], dict(provider="local", model="local/llama", base_url=LOCAL + "/v1", api_key=""))
    # The page shows a saved address as working only while the administration holds it; an address of its own or none: always.
    assert rust_server.get("/api/provider", headers=auth(owner)).json()["address_approved"] is True
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin=%s AND purpose='provider'", (LOCAL,))
    assert rust_server.get("/api/provider", headers=auth(owner)).json()["address_approved"] is False
    engine.store_provider(user["id"], dict(provider="local", model="local/llama", base_url="", api_key=""))
    assert rust_server.get("/api/provider", headers=auth(owner)).json()["address_approved"] is True
    engine.store_provider(user["id"], dict(provider="local", model="local/llama", base_url=LOCAL + "/v1", api_key=""))
    response = rust_server.get("/api/provider/models", headers=auth(owner))
    assert response.status_code == 403 and response.json()["detail"] == NOT_APPROVED, response.text


@pytest.mark.parametrize("value", [None, [], ["provider"], 42, "provider"])
def test_native_provider_non_object_body_is_rejected(rust_server, value):
    owner, user = account()
    response = rust_server.post("/api/provider", json=value, headers=auth(owner))
    assert response.status_code == 422, response.text
    assert engine.load_config(user["id"]) == {}


OLD_WORDINGS = ("Diese Anbieteradresse ist nicht mehr von der Serververwaltung freigegeben", "Diese Anbieteradresse ist nicht mehr freigegeben",
                "Die Modelladresse ist nicht mehr freigegeben")


def test_a_provider_address_that_is_not_approved_has_one_sentence_everywhere():
    """Not approved, and no longer approved: the same state, the same sentence, in the server, the page and the English list."""
    root = Path(__file__).resolve().parents[1]
    files = [path for folder in ("rust/src", "web/src", "web/tests", "tests", "docs", "server") for path in (root / folder).rglob("*")
             if path.suffix in {".rs", ".ts", ".tsx", ".js", ".json", ".md", ".py"} and path.is_file() and "node_modules" not in path.parts
             and "migrations" not in path.parts and path != Path(__file__).resolve()]
    back = [f"{path.relative_to(root)}: {old}" for path in files for old in OLD_WORDINGS if old in path.read_text(encoding="utf-8")]
    assert not back, "One sentence (" + NOT_APPROVED + "), not:\n" + "\n".join(back)
    assert NOT_APPROVED in (root / "rust/src/provider.rs").read_text(encoding="utf-8")
