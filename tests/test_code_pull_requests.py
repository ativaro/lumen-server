"""Pull requests of `lumen-code-agent` against a local stand-in Git server over real TLS.

The decisions (stale or unpushed commits, foreign links, paging limits, credential output) are unit tests
of rust/code-agent/src/pulls.rs; here the agent talks HTTPS, Git's smart HTTP and a credential helper."""
import json
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pytest
from test_code_external_execution import AGENT
from test_code_git_actions import commit, environment, git

TOKEN = "synthetic-token"


def certificates(folder, kind):
    """A test authority and the server certificate it signed for 127.0.0.1."""
    key = ["-newkey", "rsa:2048"] if kind == "rsa" else ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
    openssl = lambda *args: subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)  # noqa: E731
    openssl("req", "-x509", *key, "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "1", "-subj", "/CN=Lumen test authority")
    openssl("req", *key, "-nodes", "-keyout", "server.key", "-out", "server.csr", "-subj", "/CN=127.0.0.1")
    (folder / "server.ext").write_text("subjectAltName=IP:127.0.0.1\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "1",
            "-extfile", "server.ext", "-out", "server.pem")
    return folder / "ca.pem"


class Forge(BaseHTTPRequestHandler):
    """Forgejo's pull-request API for `team/app` and Git's ref advertisement of its branch."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, value, status=200, chunked=False, content_type="application/json", headers=()):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for header in headers:
            self.send_header(*header)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (data[:7], data[7:]):
                if part:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
            self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def answer(self, method):
        forge, path = self.server.forge, self.path
        if path.startswith("/team/app.git/info/refs"):
            line = f"{forge['head']} refs/heads/lumen/fix\0side-band-64k\n".encode()
            pkt = lambda data: b"%04x%s" % (len(data) + 4, data)  # noqa: E731
            return self.reply(pkt(b"# service=git-upload-pack\n") + b"0000" + pkt(line) + b"0000",
                              content_type="application/x-git-upload-pack-advertisement")
        forge["calls"].append((method, path, self.headers.get("Authorization"), self.headers.get("User-Agent")))
        if forge.get("status"):
            return self.reply({}, status=forge["status"], headers=[("Location", "https://127.0.0.1/elsewhere")])
        if forge.get("large"):
            return self.reply(b"[" + b'"x",' * 300000 + b'"x"]')
        api = "/api/v1/repos/team/app"
        if method == "POST" and path == api + "/pulls":
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            row = dict(number=7, html_url=forge["origin"] + "/team/app/pulls/7", state="open", title=body["title"],
                       head=dict(ref=body["head"], sha=forge["head"], repo={"full_name": "team/app"}), base={"ref": body["base"]})
            forge["rows"].append(row)
            return self.reply(row, status=201)
        if path.startswith(api + "/pulls?"):
            return self.reply(forge["rows"], chunked=True)
        if path.startswith(api + "/issues/7/comments?"):
            return self.reply([dict(user={"login": "reviewer"}, body="Check empty input")])
        if path.startswith(api + "/pulls/7/reviews?"):
            return self.reply([dict(id=11, user={"login": "reviewer"}, body="One correction", state="REQUEST_CHANGES")])
        if path.startswith(api + "/pulls/7/reviews/11/comments?"):
            return self.reply([dict(user={"login": "reviewer"}, body="Here", path="sum.py", new_position=2)])
        return self.reply({"message": "not found"}, status=404)

    def do_GET(self):
        self.answer("GET")

    def do_POST(self):
        self.answer("POST")


@pytest.fixture(params=[("ec", ssl.TLSVersion.TLSv1_3), ("rsa", ssl.TLSVersion.TLSv1_2)], ids=["ecdsa-tls13", "rsa-tls12"])
def forge(request, tmp_path, monkeypatch):
    kind, version = request.param
    authority = certificates(tmp_path, kind)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = context.maximum_version = version
    context.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Forge)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    origin = f"https://127.0.0.1:{server.server_address[1]}"
    working = tmp_path / "working"
    working.mkdir()
    monkeypatch.chdir(working)
    git("init", "--initial-branch=lumen/fix")
    head = commit()
    git("remote", "add", "origin", origin + "/team/app.git")
    # The build account's credential helper: the secret never leaves the build machine.
    git("config", "credential.helper", f"!f() {{ test \"$1\" = get && echo username=lumen && echo password={TOKEN}; }}; f")
    server.forge = dict(origin=origin, head=head, rows=[], calls=[])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.forge, dict(SSL_CERT_FILE=str(authority), GIT_SSL_CAINFO=str(authority))
    finally:
        server.shutdown()


def agent(payload, trust):
    result = subprocess.run([AGENT, "git", json.dumps(payload)], capture_output=True, text=True, env=environment() | trust)
    return result.returncode, json.loads(result.stdout)


def test_create_repeat_and_read_the_same_pull_request(forge):
    state, trust = forge
    payload = dict(operation="pr_create", provider="forgejo", base="main", expected_head=state["head"],
                   title="Fix input", body="Review this change")
    code, created = agent(payload, trust)
    assert code == 0, created
    pull = created["pull_request"]
    assert (pull["created"], pull["number"], pull["url"]) == (True, 7, state["origin"] + "/team/app/pulls/7")
    assert [row["body"] for row in pull["feedback"]] == ["Check empty input", "Here", "One correction"]
    assert pull["feedback"][1]["line"] == 2 and pull["feedback"][2]["state"] == "REQUEST_CHANGES"
    code, again = agent(payload, trust)
    assert code == 0 and again["pull_request"]["created"] is False and again["pull_request"]["number"] == 7
    code, inspected = agent(dict(payload, operation="pr_inspect"), trust)
    assert code == 0 and inspected["pull_request"]["number"] == 7
    assert [call[0] for call in state["calls"]].count("POST") == 1
    assert {call[2] for call in state["calls"]} == {"Basic bHVtZW46c3ludGhldGljLXRva2Vu"}
    assert {call[3] for call in state["calls"]} == {"lumen-code-agent"}
    assert TOKEN not in json.dumps([created, again, inspected])


def test_untrusted_redirected_refused_or_oversized_answers_are_not_used(forge, tmp_path):
    state, trust = forge
    inspect = dict(operation="pr_inspect", provider="forgejo", base="main")
    other = tmp_path / "other"
    other.mkdir()
    # Another authority: the handshake fails before any request reaches the server.
    assert agent(inspect, dict(trust, SSL_CERT_FILE=str(certificates(other, "ec")))) == (1, {"error": "Git-Server nicht erreichbar."})
    assert state["calls"] == []
    for status in (302, 403):
        state["status"] = status
        code, refused = agent(inspect, trust)
        assert code == 1 and refused["error"].startswith(f"Git-Server hat die Anfrage abgewiesen (HTTP {status}).")
    # A redirect is not followed.
    assert len(state["calls"]) == 2
    state.update(status=None, large=True)
    assert agent(inspect, trust) == (1, {"error": "Git-Server-Antwort ist zu groß."})
    state["large"] = False
    create = dict(inspect, operation="pr_create", expected_head=state["head"], title="Fix")
    Path("file.txt").write_text("not committed")
    assert agent(create, trust)[1]["error"].startswith("Der geprüfte Commit wurde geändert.")
    assert [call[0] for call in state["calls"]].count("POST") == 0
