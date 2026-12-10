"""Lumen Server in a LAN without Internet: what a browser loads on its own, and where the gateway lets it connect, is the
server itself. A host name anywhere in these places would be a request that waits for the Internet at every start."""
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
WEB = ROOT / "web"
# Namespace names of XML and SVG: written in files, never requested.
NAMESPACE = re.compile(r"http://www\.w3\.org/(1999|2000)/[a-z0-9]+")
ADDRESS = re.compile(r"(?:https?|wss?)://[A-Za-z0-9.\[-]+")


def loaded_files():
    pages = [WEB / name for name in ("index.html", "recovery.html", "mobile-vault.html", "inbox-offline.html")]
    public = [path for path in (WEB / "public").rglob("*") if path.suffix in {".html", ".css", ".js", ".svg"}]
    styles = list((WEB / "src").glob("*.css"))
    return pages + public + styles


def test_the_pages_the_browser_loads_by_itself_name_no_other_host():
    files = loaded_files()
    assert len(files) > 50
    found = {}
    for path in files:
        for address in ADDRESS.findall(NAMESPACE.sub("", path.read_text(encoding="utf-8"))):
            found.setdefault(address, path.relative_to(ROOT).as_posix())
    assert found == {}, "a start page, style sheet, script or icon names a host: " + str(found)


def test_the_gateway_allows_the_browser_only_itself_and_the_set_up_meeting_server():
    caddy = (ROOT / "deploy/Caddyfile").read_text()
    policies = re.findall(r'Content-Security-Policy "([^"]+)"', caddy)
    assert len(policies) == 2
    for policy in policies:
        for rule in policy.split(";"):
            words = rule.split()
            if not words:
                continue
            # No address in any rule; the one value that is not fixed is LiveKit's, which the operator sets up.
            assert not ADDRESS.search(rule), rule
            variables = [word for word in words if word.startswith("{$")]
            assert variables in ([], ["{$LUMEN_LIVEKIT_URL}"]), rule
    page = next(policy for policy in policies if "default-src 'self'" in policy)
    assert "connect-src 'self' {$LUMEN_LIVEKIT_URL}" in page
    assert "font-src 'self'" in page and "img-src 'self' blob:" in page
