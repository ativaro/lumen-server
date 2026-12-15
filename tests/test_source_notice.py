"""AGPL section 13: everyone who uses a Lumen Server finds where the source code of the running version is.

The one place of the public address is the line `Source:` of licenses/SOURCE.txt, which the web image serves as
/notices/SOURCE.txt. The sign-in page and Settings > About only link there."""
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
NOTICE = ROOT / "licenses/SOURCE.txt"
LINK = 'href="/notices/SOURCE.txt"'


def test_the_notice_names_the_license_and_the_way_to_the_source():
    text = NOTICE.read_text()
    assert "AGPL-3.0-only" in text and "section 13" in text and "operator" in text
    assert re.search(r"^Source:\s+\S+\s*$", text, re.M)
    # The file becomes public with the source: plain text without paths or mail addresses.
    assert text.isascii() and not re.search(r"/home/|@", text)


def test_the_source_address_is_set():
    """Red until the public address stands on the line `Source:` of licenses/SOURCE.txt (the only place for it)."""
    address = re.search(r"^Source:\s+(\S+)\s*$", NOTICE.read_text(), re.M)[1]
    assert re.fullmatch(r"https://[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?", address) and not re.search(
        r"example|invalid|localhost|\.local\b|\.internal\b|//\d+\.\d+\.\d+\.\d+", address
    ), f"licenses/SOURCE.txt: set the public address of the source code on the line `Source:` (now {address})"


def test_the_link_is_on_the_sign_in_page_and_in_settings_about():
    main = (ROOT / "web/src/main.tsx").read_text()
    assert LINK in main[main.index("function Auth(") : main.index("function App() {")]
    assert LINK in (ROOT / "web/src/settings.tsx").read_text()
    assert (ROOT / "deploy/Dockerfile.web").read_text().count("COPY licenses /srv/notices\n") == 1


@pytest.mark.skipif(not os.getenv("LUMEN_CADDY_TEST_IMAGE"), reason="Explicit pinned gateway image required")
def test_the_gateway_serves_the_notice_without_signing_in(tmp_path):
    web = tmp_path / "srv"
    (web / "notices").mkdir(parents=True)
    (web / "index.html").write_text("the app")
    shutil.copy(NOTICE, web / "notices/SOURCE.txt")  # where `COPY licenses /srv/notices` puts it
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = (
        (ROOT / "deploy/Caddyfile").read_text().replace("{$LUMEN_WEB_ADDRESS}", f"http://127.0.0.1:{port}")
        .replace(" {$LUMEN_WEB_TLS}\n", "").replace("{$LUMEN_PROXY_SCHEME}", "http")
    )
    name = "lumen-source-notice-" + uuid4().hex[:10]
    command = ["docker", "run", "--rm", "-i", "--name", name, "--network", "host", "--read-only", "--tmpfs", "/tmp:rw,size=32m",
               "-v", f"{web}:/srv:ro", "-e", "XDG_DATA_HOME=/tmp/caddy", "--entrypoint", "caddy",
               os.environ["LUMEN_CADDY_TEST_IMAGE"], "run", "--config", "/dev/stdin", "--adapter", "caddyfile"]
    try:
        with (tmp_path / "gateway.log").open("wb") as log:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=log)
            process.stdin.write(config.encode())
            process.stdin.close()
            deadline = time.monotonic() + 15
            while True:
                assert process.poll() is None, "Gateway exited"
                try:
                    # No cookie, no header: nobody is signed in.
                    reply = httpx.get(f"http://127.0.0.1:{port}/notices/SOURCE.txt", trust_env=False, timeout=3)
                    break
                except httpx.ConnectError:
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
    finally:
        subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=15)
    assert reply.status_code == 200 and reply.headers["content-type"].startswith("text/plain")
    assert reply.text == NOTICE.read_text() and "set-cookie" not in reply.headers
