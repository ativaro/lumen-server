"""Compose's only trusted forwarding peer is Caddy on its own internal network."""
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("name", ["compose.yaml", "deploy/container/compose.yaml"])
def test_compose_runs_one_native_owner_behind_the_gateway(name):
    config = yaml.safe_load((ROOT / name).read_text())
    services = config["services"]
    api, web = services["api"], services["web"]
    assert set(services) == {"db", "api", "code-runtime", "worker", "rest", "web"}
    assert api["command"] == ["/usr/local/bin/lumen-backend", "api"]
    assert services["worker"]["command"] == ["/usr/local/bin/lumen-backend", "worker"]
    assert api["environment"]["LUMEN_RUST_LISTEN"] == "0.0.0.0:8090"
    # The images carry no Python; health checks are the native program too.
    assert api["healthcheck"]["test"] == ["CMD", "/usr/local/bin/lumen-backend", "probe", "http://127.0.0.1:8090/readyz",
                                          "--status", "204"]
    assert "python" not in (ROOT / name).read_text().lower()
    # The native owner believes X-Forwarded-For from exactly the gateway's address
    # (tests/test_rust_auth.py proves that a spoofed header from anyone else is ignored).
    assert api["environment"]["FORWARDED_ALLOW_IPS"] == web["networks"]["proxy"]["ipv4_address"]
    assert not api.get("ports")
    assert config["networks"]["proxy"]["internal"] is True
    assert "private" not in web["networks"]
    assert api["networks"]["proxy"]["aliases"] == ["lumen-proxy-api"]
    assert "lumen-proxy-api" not in str(api["networks"]["outside"])
    caddy = (ROOT / "deploy/Caddyfile").read_text()
    # Previews and the API both reach the one native owner; beside them only meetings' signalling goes to LiveKit.
    native = "reverse_proxy {$LUMEN_API_UPSTREAM:lumen-proxy-api:8090}"
    assert caddy.count(native) == 2 and caddy.count("reverse_proxy") == 3
    assert "handle /rtc* {\n  reverse_proxy {$LUMEN_LIVEKIT_UPSTREAM:livekit.invalid:7880}\n }" in caddy
    assert ":8000" not in (ROOT / name).read_text().replace("http://rest:8000", "")
