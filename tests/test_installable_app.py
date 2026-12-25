"""Lumen as an app of the browser: the manifest names files that exist, and the gateway serves it and answers a share
that no service worker took (`web/public/manifest.webmanifest`, `web/public/sw.js`)."""
import json
import os
import shutil
import struct
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from caddy_gateway import start

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "web/public"
MANIFEST = PUBLIC / "manifest.webmanifest"


def test_the_manifest_makes_an_app_that_takes_what_others_share():
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["name"] == "Lumen" and manifest["display"] == "standalone" and manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        data = (PUBLIC / icon["src"].lstrip("/")).read_bytes()
        assert data.startswith(b"\x89PNG") and "%dx%d" % struct.unpack(">II", data[16:24]) == icon["sizes"]
    assert {icon["sizes"] for icon in manifest["icons"]} == {"192x192", "512x512"}
    assert any(icon.get("purpose") == "maskable" for icon in manifest["icons"])
    target = manifest["share_target"]
    assert (target["action"], target["method"], target["enctype"]) == ("/share", "POST", "multipart/form-data")
    assert "url.pathname==='/share'" in (PUBLIC / "sw.js").read_text()


@pytest.mark.skipif(not os.getenv("LUMEN_CADDY_TEST_IMAGE"), reason="Explicit pinned gateway image required")
def test_the_gateway_serves_the_manifest_and_answers_a_share_without_a_worker(tmp_path):
    web = tmp_path / "srv"
    web.mkdir()
    (web / "index.html").write_text("the app")
    shutil.copy(MANIFEST, web / "manifest.webmanifest")
    config = (ROOT / "deploy/Caddyfile").read_text().replace(" {$LUMEN_WEB_TLS}\n", "").replace("{$LUMEN_PROXY_SCHEME}", "http")
    name = "lumen-app-gateway-" + uuid4().hex[:10]
    try:
        with (tmp_path / "gateway.log").open("wb") as log:
            port = start(name, lambda port: config.replace("{$LUMEN_WEB_ADDRESS}", f"http://127.0.0.1:{port}"), log,
                         docker_args=("-v", f"{web}:/srv:ro"))
        base = f"http://127.0.0.1:{port}"
        served = httpx.get(base + "/manifest.webmanifest", trust_env=False, timeout=3)
        shared = httpx.post(base + "/share", data={"text": "x"}, files={"files": ("a.txt", b"x")}, trust_env=False,
                            timeout=3)
    finally:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=15)
    assert served.status_code == 200 and served.headers["content-type"] == "application/manifest+json"
    assert shared.status_code == 303 and shared.headers["location"] == "/?share=failed" and "set-cookie" not in shared.headers
