"""Image model setup uses the native isolated engine and keeps the text provider unchanged."""

from concurrent.futures import ThreadPoolExecutor
import time

import httpx

from test_rust_provider_models import runtime as runtime
from test_rust_api import rust_server as rust_server, auth
from test_auth import account
import service_keys as engine
def setup():
    owner, user = account()
    engine.store_provider(user["id"], dict(provider="text", model="text/one", api_key="private-text-key"))
    return owner, user


def test_image_preview_probe_and_clear_keep_text_provider_and_encrypt_key(runtime):
    client, root = runtime
    owner, user = setup()
    before = engine.load_config(user["id"])
    body = dict(provider="image", model="image/one", api_key="private-image-key")
    preview = client.post("/api/provider/vision/models", headers=auth(owner), json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()[0]["provider"] == "image"
    assert engine.load_config(user["id"]) == before
    reply = client.put("/api/provider/vision", headers=auth(owner), json=body)
    assert reply.status_code == 200, reply.text
    assert reply.json()["configured"] and "private" not in reply.text
    cfg = engine.load_config(user["id"])
    assert cfg["vision"]["model"] == "image/one" and cfg["vision"]["api_key"] == "private-image-key"
    assert cfg["vision"]["verified_at"] and {k: cfg[k] for k in before} == before
    assert not list(root.rglob("pid"))
    reply = client.put("/api/provider/vision", headers=auth(owner), json={"model": ""})
    assert reply.status_code == 200 and not reply.json()["configured"]
    assert engine.load_config(user["id"]) == {**before, "vision": {}}


def test_failed_pixel_probe_preserves_existing_provider(runtime):
    client, root = runtime
    owner, user = setup()
    before = engine.load_config(user["id"])
    reply = client.put(
        "/api/provider/vision",
        headers=auth(owner),
        json=dict(provider="wrongimage", model="one", api_key="private-image-key"),
    )
    assert reply.status_code == 422, reply.text
    assert engine.load_config(user["id"]) == before and not list(root.rglob("pid"))


def test_image_setup_rechecks_current_settings_and_is_exclusive(runtime):
    client, root = runtime
    owner, user = setup()
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            client.put,
            "/api/provider/vision",
            headers=headers,
            json=dict(provider="slowimage", model="one", api_key="private-image-key"),
        )
        deadline = time.monotonic() + 4
        while not list(root.rglob("image-prompt.json")):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert (
            client.post(
                "/api/provider/models",
                headers=headers,
                json=dict(provider="image", model="one", api_key="private-image-key"),
            ).status_code
            == 429
        )
        changed = dict(provider="changed", model="changed/one", api_key="private-new-key")
        engine.store_provider(user["id"], changed)
        reply = future.result(timeout=4)
    assert reply.status_code == 409, reply.text
    assert engine.load_config(user["id"]) == changed and not list(root.rglob("pid"))


def test_image_setup_goes_with_its_caller_and_frees_the_person(runtime):
    """The image check is built like the connection check: its lock (one per person) and its engine belong to the request.
    When the caller goes away (tab closed, "Abbrechen") the check ends with it, nothing is saved, and the person can start
    the next one at once."""
    client, root = runtime
    owner, user = setup()
    before = engine.load_config(user["id"])
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            client.put,
            "/api/provider/vision",
            headers=headers,
            json=dict(provider="deadline", model="one", api_key="private-image-key"),
            timeout=4,
        )
        deadline = time.monotonic() + 3
        while not list(root.rglob("image-prompt.json")) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert list(root.rglob("image-prompt.json"))
        assert client.get("/api/provider/models", headers=headers).status_code == 429
        # The caller gives up (a read timeout closes the connection).
        assert isinstance(pending.exception(timeout=10), httpx.ReadTimeout)
    deadline = time.monotonic() + 5
    while True:
        status = client.get("/api/provider/models", headers=headers).status_code
        if status != 429 or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert status == 200, "the lock of the person outlived the request"
    deadline = time.monotonic() + 5
    while list(root.rglob("pid")) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not list(root.rglob("pid")), "the engine of the check outlived the request"
    assert engine.load_config(user["id"]) == before


def test_image_setup_rejects_csrf_and_device_clients(runtime):
    client, _ = runtime
    owner, _ = setup()
    headers = auth(owner)
    headers.pop("X-Lumen-CSRF")
    assert client.put("/api/provider/vision", headers=headers, json={"model": ""}).status_code == 403

    from test_project_sync import paired

    _, device = paired(owner, ["tasks"])
    assert (
        client.put(
            "/api/provider/vision", headers={"Authorization": "Bearer " + device["token"]}, json={"model": ""}
        ).status_code
        == 403
    )


def test_image_keys_are_retained_only_for_the_same_provider_or_explicit_main_copy(runtime):
    client, _ = runtime
    owner, user = setup()
    headers = auth(owner)
    body = dict(provider="image", model="one", api_key="private-image-key")
    assert client.put("/api/provider/vision", headers=headers, json=body).status_code == 200
    assert (
        client.put(
            "/api/provider/vision", headers=headers, json=dict(provider="image", model="next")
        ).status_code
        == 200
    )
    assert engine.load_config(user["id"])["vision"]["api_key"] == "private-image-key"
    assert (
        client.put(
            "/api/provider/vision", headers=headers, json=dict(model="shared", use_main=True)
        ).status_code
        == 200
    )
    cfg = engine.load_config(user["id"])
    assert cfg["model"] == "text/one" and cfg["vision"]["model"] == "text/shared"
    assert cfg["vision"]["api_key"] == cfg["api_key"] == "private-text-key"
    before = dict(cfg)
    reply = client.post("/api/provider/vision/models", headers=headers, json={})
    assert reply.status_code == 400
    assert engine.load_config(user["id"]) == before


def test_a_connection_with_the_main_access_takes_no_live_voice_along(runtime):
    client, _ = runtime
    owner, user = setup()
    live = dict(provider="openai", api_key="private-live-key", model="openai/gpt-live-1.2", base_url="")
    engine.store_provider(user["id"], dict(engine.load_config(user["id"]), live=live))
    reply = client.put("/api/provider/vision", headers=auth(owner), json=dict(model="shared", use_main=True))
    assert reply.status_code == 200, reply.text
    cfg = engine.load_config(user["id"])
    assert cfg["live"] == live and "live" not in cfg["vision"]
