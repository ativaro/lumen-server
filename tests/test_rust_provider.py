"""Native provider settings preserve explicit provider choices and encrypted keys."""

import pytest

from server import engine
from server.db import connection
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


def test_native_provider_normalizes_input_without_changing_origin_policy(rust_server):
    owner, user = account()
    allow(user)
    body = dict(
        provider="custom", model="  model  ", base_url="  HTTPS://model.test/v1/  ", api_key="  private  "
    )
    expected = engine.provider_config(engine.Provider(**body), {})
    response = rust_server.post("/api/provider", json=body, headers=auth(owner))
    assert response.status_code == 200, response.text
    assert engine.load_config(user["id"]) == expected
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin='https://model.test' AND purpose='provider'")
    assert rust_server.post("/api/provider", json=body, headers=auth(owner)).status_code == 400
    assert engine.load_config(user["id"]) == expected


@pytest.mark.parametrize("value", [None, [], ["provider"], 42, "provider"])
def test_native_provider_non_object_body_is_rejected(rust_server, value):
    owner, user = account()
    response = rust_server.post("/api/provider", json=value, headers=auth(owner))
    assert response.status_code == 422, response.text
    assert engine.load_config(user["id"]) == {}
