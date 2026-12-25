"""Google goes only over the person's own service connection (Google's MCP servers).

Lumen's own sign-in with Google, its settings and Google's mail servers must not come back. That the
server offers no Google provider and refuses to start a sign-in is checked in test_inbox_oauth.py.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMER = (
    "LUMEN_INBOX_GOOGLE",
    'https://mail.google.com/"',
    "imap.gmail.com",
    "accounts.google.com/o/oauth2",
    "oauth/callback/google",
)


def test_the_former_google_sign_in_does_not_come_back():
    files = [
        path
        for pattern in ("rust/src/**/*.rs", "web/src/**/*.ts*", "compose*.yaml", "deploy/**/*.y*ml")
        for path in ROOT.glob(pattern)
    ]
    assert len(files) > 100, "the search must see the tree"
    found = [
        f"{path.relative_to(ROOT)}: {marker}"
        for path in files
        for marker in FORMER
        if marker in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert not found, found
