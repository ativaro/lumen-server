"""Compose's only trusted forwarding peer is Caddy on its own internal network."""
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("name", ["compose.yaml", "deploy/container/compose.yaml"])
def test_compose_runs_one_native_owner_behind_the_gateway(name):
    config = yaml.safe_load((ROOT / name).read_text())
    services = config["services"]
    api, web = services["api"], services["web"]
    # The installation brings its own meeting service, in a profile so that no `up` starts it (updater/src/meetings.rs).
    meet = services.pop("lumen-meet", None)
    assert (meet is None) == (name == "compose.yaml")
    assert set(services) == {"db", "api", "code-runtime", "worker", "rest", "web"}
    if meet:
        assert meet["profiles"] == ["meet"] and meet["user"] == "10001:10001"
        # Fixed by digest, and from the registry the update service names (no Docker Hub for an installation).
        assert re.fullmatch(r"\$\{LUMEN_MEET_REGISTRY:-livekit\}/livekit-server:v[0-9.]+@sha256:[a-f0-9]{64}", meet["image"])
        assert meet["read_only"] and meet["cap_drop"] == ["ALL"] and meet["security_opt"] == ["no-new-privileges:true"]
        assert meet["mem_limit"] and meet["networks"] == ["outside"] and "private" not in meet["networks"]
        # The STUN entry only keeps clients from a foreign service. On the media port a browser would take every packet
        # from the server for an answer of that entry, and sound and picture would never come over UDP.
        rtc = meet["environment"]["LIVEKIT_CONFIG"]
        stun = rtc.split("stun_servers:")[1].split("\n")[0]
        assert "LUMEN_MEET_ADDRESS" in stun and "LUMEN_MEET_UDP" not in stun
        # Devices reach the two ports under the numbers the service names to them.
        assert meet["ports"] == [
            "${LUMEN_BIND:-127.0.0.1}:${LUMEN_MEET_%s:-%d}:${LUMEN_MEET_%s:-%d}/%s" % (kind, port, kind, port, kind.lower())
            for kind, port in (("TCP", 7881), ("UDP", 7882))]
        # Only the key folder of its own, nothing else of the data folder.
        assert [volume["source"] for volume in meet["volumes"]] == ["${LUMEN_INSTALL_ROOT:?}/keys/meetings"]
        assert meet["volumes"][0]["read_only"] is True
    # The network of code-runtime and worker ends with the api container, so the program restarts inside it.
    assert api["command"][:2] == ["/bin/sh", "-c"] and "/usr/local/bin/lumen-backend api &" in api["command"][2]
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
    assert ("handle /rtc* {\n  forward_auth {$LUMEN_API_UPSTREAM:lumen-proxy-api:8090} {\n   uri /api/internal/meeting-gate?"
            "\n  }\n  reverse_proxy {$LUMEN_LIVEKIT_UPSTREAM:livekit.invalid:7880}\n }") in caddy
    assert ":8000" not in (ROOT / name).read_text().replace("http://rest:8000", "")


@pytest.mark.parametrize("name", ["compose.yaml", "deploy/container/compose.yaml"])
def test_api_program_restarts_in_place_and_stops_on_term(name, tmp_path):
    """The shell around the API: a dead program comes back without the shell ending; TERM reaches it and ends both."""
    script = yaml.safe_load((ROOT / name).read_text())["services"]["api"]["command"][2].replace("$$", "$")
    starts = tmp_path / "starts"
    program = tmp_path / "api"
    # The first start dies like an API before its database; the second one stays and drains on TERM.
    program.write_text(f"""#!/bin/sh
echo start >>{starts}
[ $(wc -l <{starts}) -gt 1 ] || exit 1
trap 'echo drained >>{starts}; exit 0' TERM
while :; do sleep 0.1; done
""")
    program.chmod(0o755)
    script = script.replace("/usr/local/bin/lumen-backend api", str(program))
    # `kill -9 -1` clears the container; here it would clear the whole login session.
    assert script.count("kill -9 -1") == 1
    script = script.replace("kill -9 -1", "true")
    assert " -1" not in script
    shell = subprocess.Popen(["/bin/sh", "-c", script], stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        for _ in range(100):
            if starts.exists() and starts.read_text().count("start") == 2:
                break
            time.sleep(0.1)
        assert starts.read_text() == "start\nstart\n" and shell.poll() is None
        time.sleep(0.3)
        shell.send_signal(signal.SIGTERM)
        _, errors = shell.communicate(timeout=5)
    finally:
        if shell.poll() is None:
            os.killpg(shell.pid, signal.SIGKILL)
    assert shell.returncode == 0 and starts.read_text().endswith("drained\n"), errors
    assert "ended with status 1, starting it again" in errors
