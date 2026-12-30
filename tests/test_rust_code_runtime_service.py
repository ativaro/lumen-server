"""The native project runtime service, driven over its HTTP surface with the real binary."""
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import time
from uuid import uuid4

import httpx
import pytest

TOKEN = "synthetic-runtime-token-" * 2


@pytest.fixture
def runtime(tmp_path):
    root = tmp_path / "code-projects"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    from pathlib import Path
    # The engine itself is replaced by a stand-in with the same start arguments; the kernel sandbox of the real
    # launcher has its own tests.
    env = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(root), LUMEN_CODE_RUNTIME_TOKEN=TOKEN,
               LUMEN_CODE_RUNTIME_PORT=str(port),
               LUMEN_CODE_ENGINE=str(Path(__file__).with_name("fake_code_engine.py")))
    process = subprocess.Popen([os.environ["LUMEN_RUST_TOOL_BINARY"], "code-runtime"], env=env)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + TOKEN}, timeout=30)
    client.root = root
    deadline = time.monotonic() + 10
    while True:
        try:
            if client.get("/health").status_code == 200:
                break
        except httpx.TransportError:
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
    try:
        yield client
    finally:
        process.terminate()
        assert process.wait(timeout=10) == 0


def project(client):
    base = f"/projects/{uuid4()}/{uuid4()}"
    created = client.post(base + "/create")
    assert created.status_code == 200, created.text
    return base, created.json()["head"]


def folder(runtime, base):
    return runtime.root / base.split("/")[2] / base.split("/")[3]


def test_capability_health_and_unknown_paths(runtime):
    assert runtime.get("/health").json() == {"ready": True, "isolated_projects": True}
    # The container probe asks the running service with the runtime's own token.
    probe = dict(PATH=os.environ["PATH"], LUMEN_CODE_RUNTIME_TOKEN=TOKEN, LUMEN_CODE_RUNTIME_PORT=str(runtime.base_url.port))
    health = [os.environ["LUMEN_RUST_TOOL_BINARY"], "code-runtime", "--health"]
    assert subprocess.run(health, env=probe, capture_output=True).returncode == 0
    assert subprocess.run(health, env=probe | {"LUMEN_CODE_RUNTIME_TOKEN": "x" * 48}, capture_output=True).returncode != 0
    assert httpx.get(str(runtime.base_url) + "/health").status_code == 403
    denied = httpx.get(str(runtime.base_url) + "/health", headers={"Authorization": "Bearer wrong"})
    assert (denied.status_code, denied.json()) == (403, {"detail": "Projektlaufzeit nicht freigegeben."})
    assert runtime.get("/projects/x").json() == {"detail": "Projekt nicht gefunden."}
    base, _ = project(runtime)
    assert runtime.get(base + "/unknown").json() == {"detail": "Projektfunktion nicht gefunden."}
    absent = runtime.get(f"/projects/{uuid4()}/{uuid4()}/status")
    assert (absent.status_code, absent.json()) == (404, {"detail": "Projektdatei noch nicht vorhanden."})
    # A second controller for the same root does not start.
    env = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(runtime.root), LUMEN_CODE_RUNTIME_TOKEN=TOKEN,
               LUMEN_CODE_RUNTIME_PORT="0")
    assert subprocess.run([os.environ["LUMEN_RUST_TOOL_BINARY"], "code-runtime"], env=env, capture_output=True,
                          timeout=10).returncode != 0


def test_files_review_and_apply(runtime):
    base, head = project(runtime)
    written = runtime.put(base + "/file", params={"path": "src/main.py"}, content=b"print(1)\n")
    assert written.json() == {"sha256": hashlib.sha256(b"print(1)\n").hexdigest()}
    read = runtime.get(base + "/file", params={"path": "src/main.py"})
    assert (read.content, read.headers["etag"]) == (b"print(1)\n", written.json()["sha256"])
    stale = runtime.put(base + "/file", params={"path": "src/main.py"}, content=b"x", headers={"If-Match": "0" * 64})
    assert (stale.status_code, stale.json()["detail"]) == (409, "Die Datei wurde inzwischen geändert. Bitte neu laden.")
    assert runtime.put(base + "/file", params={"path": "../x"}, content=b"x").status_code == 422
    assert runtime.get(base + "/file", params={"path": "absent"}).json() == {"detail": "Projektdatei noch nicht vorhanden."}
    script = runtime.put(base + "/file", params={"path": "run.sh"}, content=b"#!/bin/sh\n", headers={"X-Executable": "true"})
    assert script.status_code == 200
    tree = runtime.get(base + "/tree").json()["items"]
    assert [(row["name"], row["directory"]) for row in tree] == [("src", True), ("run.sh", False)]
    status = runtime.get(base + "/status").json()
    assert status["head"] == head and status["changes"] is True and status["mode"] == "build"
    assert status["execution"] == {"target": "", "available": True, "mcp": [], "items": []}
    assert set(status["ports"]) == {"PORT"} and status["ports"]["PORT"] == status["preview_port"]
    review = runtime.get(base + "/diff").json()
    assert "+print(1)" in review["output"] and review["head"] == head and review["next"] is None
    patch = runtime.get(base + "/patch", params={"tree": review["tree"]})
    assert b"+print(1)" in patch.content and "lumen-project.patch" in patch.headers["content-disposition"]
    assert runtime.get(base + "/diff", params={"head": "f" * 40}).status_code == 409
    applied = runtime.post(base + "/apply", json={"head": head, "tree": review["tree"]}).json()["head"]
    assert applied != head and runtime.get(base + "/status").json()["changes"] is False
    assert runtime.post(base + "/apply", json={"head": head, "tree": review["tree"]}).status_code == 409
    fingerprint = runtime.get(base + "/evidence").json()["current"]
    assert len(fingerprint) == 64
    # The database-owned head of a request never moves the project branch.
    pinned = runtime.get(base + "/status", headers={"X-Lumen-Code-Head": head}).json()
    assert pinned["head"] == head and pinned["changes"] is True
    assert runtime.get(base + "/status", headers={"X-Lumen-Code-Head": "nope"}).status_code == 422


def test_project_git_config_cannot_run_a_controller_command(runtime, tmp_path):
    base, head = project(runtime)
    marker = tmp_path / "unexpected"
    config = b'[core]\n hooksPath=/tmp\n[filter "evil"]\n clean=touch ' + str(marker).encode() + b"\n"
    for name, content in ((".git/config", config), (".gitattributes", b"* filter=evil\n"), ("real.txt", b"project file")):
        assert runtime.put(base + "/file", params={"path": name}, content=content).status_code == 200
    review = runtime.get(base + "/diff").json()
    assert runtime.post(base + "/apply", json={"head": head, "tree": review["tree"]}).status_code == 200
    assert runtime.get(base + "/status").json()["changes"] is False
    assert not marker.exists()
    assert runtime.get(base + "/file", params={"path": "real.txt"}).content == b"project file"
    # The project's own Git folder is not listed as project content.
    assert ".git" not in [row["name"] for row in runtime.get(base + "/tree").json()["items"]]


def test_large_diff_is_paged_without_a_file_size_rule(runtime):
    base, _ = project(runtime)
    chunks = (b"x" * 1048576 for _ in range(12))
    assert runtime.put(base + "/file", params={"path": "large.txt"}, content=chunks).status_code == 200
    page = runtime.get(base + "/diff").json()
    assert len(page["output"]) <= 65536 and page["next"] == 65536
    following = runtime.get(base + "/diff", params={"tree": page["tree"], "offset": page["next"]}).json()
    assert following["output"] and following["offset"] == 65536
    assert runtime.get(base + "/diff", params={"offset": "x"}).status_code == 422
    with runtime.stream("GET", base + "/patch", params={"tree": page["tree"]}) as patch:
        assert sum(len(chunk) for chunk in patch.iter_bytes()) > 12 * 1048576
    with runtime.stream("GET", base + "/file", params={"path": "large.txt"}) as large:
        assert int(large.headers["content-length"]) == 12 * 1048576
        assert sum(len(chunk) for chunk in large.iter_bytes()) == 12 * 1048576


def test_real_project_keeps_large_files_assets_and_many_files(runtime):
    base, head = project(runtime)
    put = lambda path, content: runtime.put(base + "/file", params={"path": path}, content=content)  # noqa: E731
    large = b"x" * (1024 * 1024)
    for path, content in (("src/large.txt", large), ("assets/logo.png", b"\x89PNG\r\n\x1a\n\x00binary"),
                          (".env.example", b"API_URL=https://example.invalid\n"), (".gitattributes", b"*.png binary\n")):
        assert put(path, content).status_code == 200
    for index in range(260):
        assert put(f"src/modules/{index}.txt", b"content\n").status_code == 200
    assert runtime.get(base + "/file", params={"path": "src/large.txt"}).content == large
    assert runtime.get(base + "/file", params={"path": "assets/logo.png"}).content.startswith(b"\x89PNG")
    assert len(runtime.get(base + "/tree", params={"path": "src/modules"}).json()["items"]) == 260
    # A whole project has no size rule: ten mebibytes arrive as a stream and are hashed on the way.
    digest = put("assets/large.bin", (b"x" * 65536 for _ in range(160))).json()["sha256"]
    assert digest == hashlib.sha256(b"x" * (10 * 1024 * 1024)).hexdigest()
    # A Linux file name with a backslash is an ordinary project file.
    assert put("src/example\\name.txt", b"actual file").status_code == 200
    assert (folder(runtime, base) / "working" / "src" / "example\\name.txt").read_bytes() == b"actual file"
    tree = runtime.get(base + "/diff").json()["tree"]
    applied = runtime.post(base + "/apply", json={"head": head, "tree": tree}).json()["head"]
    assert applied != head and runtime.get(base + "/status").json()["changes"] is False


def test_project_git_history_and_staged_changes_are_not_modified(runtime):
    base, head = project(runtime)
    working = folder(runtime, base) / "working"
    git = lambda *args: subprocess.run(["git", *args], cwd=working, check=True, capture_output=True,  # noqa: E731
                                       env=dict(PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null"))
    git("init", "--initial-branch=my-branch")
    for path, content in ((".gitmodules", b'[submodule "lib"]\npath = lib\nurl = https://example.invalid/lib\n'),
                          ("staged.txt", b"keep staged\n")):
        assert runtime.put(base + "/file", params={"path": path}, content=content).status_code == 200
    git("add", "staged.txt")
    before = (working / ".git/index").read_bytes(), (working / ".git/HEAD").read_bytes()
    tree = runtime.get(base + "/diff").json()["tree"]
    assert runtime.post(base + "/apply", json={"head": head, "tree": tree}).status_code == 200
    assert ((working / ".git/index").read_bytes(), (working / ".git/HEAD").read_bytes()) == before


def test_identical_initialization_retry_does_not_replace_existing_files(runtime):
    base, head = project(runtime)
    assert runtime.put(base + "/file", params={"path": "keep.txt"}, content=b"my new work").status_code == 200
    assert runtime.post(base + "/create").json()["head"] == head
    different = runtime.post(base + "/create", json={"remote": "https://example.invalid/different.git"})
    assert 400 <= different.status_code < 500, different.text
    assert runtime.get(base + "/file", params={"path": "keep.txt"}).content == b"my new work"


def test_a_failed_private_clone_keeps_the_token_out_of_the_project_and_the_answer(runtime):
    base, token = f"/projects/{uuid4()}/{uuid4()}", "secret-" + uuid4().hex
    body = {"remote": "https://git.invalid/private.git", "access": {"username": "kai", "token": token}}
    answer = runtime.post(base + "/create", json=body)
    assert answer.status_code == 409 and "Das Repository wurde nicht geklont." in answer.json()["detail"], answer.text
    assert token not in answer.text
    files = [path for path in runtime.root.rglob("*") if path.is_file()]
    assert files and all(token.encode() not in path.read_bytes() for path in files)
    # The retry with another token is the same import: the access is not part of it.
    again = runtime.post(base + "/create", json={**body, "access": {"username": "", "token": "other-" + token}})
    assert "Das Repository wurde nicht geklont." in again.json()["detail"], again.text
    # A failed clone imports nothing: the address can be corrected, or the project starts without one.
    corrected = runtime.post(base + "/create", json={"remote": "https://git.invalid/corrected.git"})
    assert "Das Repository wurde nicht geklont." in corrected.json()["detail"], corrected.text
    assert runtime.post(base + "/create", json={"remote": None}).status_code == 200


def test_archives_cross_python_tarfile_in_both_directions(runtime):
    base, _ = project(runtime)
    long_name = "deep/" + "n" * 120 + "/ünïcode-" + "x" * 80 + ".txt"
    for name, content in (("a.txt", b"a\n"), (long_name, b"long\n")):
        assert runtime.put(base + "/file", params={"path": name}, content=content).status_code == 200
    exported = runtime.get(base + "/export")
    assert exported.headers["content-type"] == "application/x-tar"
    with tarfile.open(fileobj=io.BytesIO(exported.content)) as archive:
        names = archive.getnames()
        assert long_name in names and "a.txt" in names
        assert archive.extractfile(long_name).read() == b"long\n"
    # A folder archive written by Python (PAX names, a link, an empty folder) imports unchanged.
    upload = io.BytesIO()
    with tarfile.open(fileobj=upload, mode="w") as archive:
        folder = tarfile.TarInfo("empty"); folder.type = tarfile.DIRTYPE; folder.mode = 0o755
        archive.addfile(folder)
        data = tarfile.TarInfo(long_name); data.size = 5; data.mode = 0o644
        archive.addfile(data, io.BytesIO(b"long\n"))
        link = tarfile.TarInfo("start"); link.type = tarfile.SYMTYPE; link.linkname = "a.txt"
        archive.addfile(link)
    imported = f"/projects/{uuid4()}/{uuid4()}"
    raw = upload.getvalue()
    done = runtime.post(imported + "/import", content=(raw[n:n + 4096] for n in range(0, len(raw), 4096)))
    assert done.status_code == 200, done.text
    assert runtime.get(imported + "/file", params={"path": long_name}).content == b"long\n"
    assert {row["name"]: row["symlink"] for row in runtime.get(imported + "/tree").json()["items"]} == {
        "deep": False, "empty": False, "start": True}
    # The same import repeats to the same head; a different one is refused.
    assert runtime.post(imported + "/import", content=raw).json() == done.json()
    assert runtime.post(imported + "/create", json={"remote": "https://example.invalid/x.git"}).status_code == 409


def test_app_folder_is_saved_once_for_the_reviewed_content(runtime):
    base, _ = project(runtime)
    owner = base.split("/")[2]
    assert runtime.put(base + "/file", params={"path": "app/index.html"}, content=b"<h1>App</h1>").status_code == 200
    snapshot = runtime.post(base + "/snapshot", json={"path": "app"}).json()
    assert snapshot["size"] > 0 and snapshot["ports"] == ["PORT"]
    app = str(uuid4())
    payload = {"app_id": app, "path": "app", "sha256": snapshot["sha256"]}
    assert runtime.put(base + "/file", params={"path": "app/late.txt"}, content=b"late").status_code == 200
    changed = runtime.post(base + "/publish", json=payload)
    assert (changed.status_code, "geändert" in changed.json()["detail"]) == (409, True)
    assert not (runtime.root / owner / app).exists()
    payload["sha256"] = runtime.post(base + "/snapshot", json={"path": "app"}).json()["sha256"]
    saved = runtime.post(base + "/publish", json=payload)
    assert saved.status_code == 200, saved.text
    assert runtime.post(base + "/publish", json=payload).json() == saved.json()
    assert runtime.post(base + "/publish", json={**payload, "path": "."}).status_code == 409
    target = f"/projects/{owner}/{app}"
    assert runtime.get(target + "/file", params={"path": "index.html"}).content == b"<h1>App</h1>"
    assert runtime.post(target + "/launch", json={}).json() == {"ready": True}
    preview = runtime.get(target + "/preview/index.html")
    assert preview.headers["content-type"] == "text/html" and "sandbox" in preview.headers["content-security-policy"]
    # Lumen asks this way whether a project has a start page: the published app has one, the project's root has none.
    assert runtime.head(target + "/preview/").status_code == 200
    assert runtime.head(base + "/preview/").status_code == 404


def test_ports_execution_and_jobs_without_a_build_target(runtime):
    base, _ = project(runtime)
    ports = runtime.post(base + "/ports", json={"names": ["API_PORT"]}).json()
    assert set(ports["ports"]) == {"PORT", "API_PORT"} and ports["connect_ports"] == []
    assert runtime.post(base + "/ports", json={"names": ["api"]}).status_code == 422
    assert runtime.post(base + "/ports", json={"names": [], "connect": [8090]}).status_code == 409
    assert runtime.post(base + "/ports", json={"names": [], "connect": [5432]}).json()["connect_ports"] == [5432]
    assert runtime.get(base + "/ports").json()["ports"] == ports["ports"]
    assert runtime.post(base + "/execution", json={"target": "builder"}).status_code == 403
    assert runtime.post(base + "/execution", json={"other": 1}).status_code == 422
    assert runtime.post(base + "/execution", json={"target": ""}).json()["target"] == ""
    assert runtime.post(base + "/launch", json={}).status_code == 409
    assert runtime.post(base + "/execution-check", json={"target": "builder"}).status_code == 500
    assert runtime.get(base + "/stdio").json()["names"] == []
    assert runtime.post(base + "/cancel-git").json() == {"cancelled": True}
    assert runtime.get(base + "/parallel").json() == {"source": None, "children": []}
    assert runtime.post("/reconcile", json={"stop": [base.split("/")[2:4]]}).json() == {"ready": True}


@pytest.mark.parametrize("stored", [None, "", "local"])
def test_a_project_without_an_ssh_target_runs_its_commands_on_lumens_computer(runtime, stored):
    base, _ = project(runtime)
    root = folder(runtime, base)
    if stored is not None:
        (root / ".execution.json").write_text(json.dumps(dict(target=stored)))
    assert runtime.get(base + "/execution").json() == dict(target="", available=True, mcp=[], items=[])
    started = runtime.post(base + "/jobs", json={"command": "pwd; echo $HOME; echo made > made.txt"})
    assert started.status_code == 200, started.text
    value, output = finished(runtime, base, started.json()["id"])
    assert (value["exit_code"], output.split()) == (0, [str(root / "working"), str(root / "home")])
    proof = value["evidence"]
    assert (proof["state"], proof["target"], proof["exit_code"]) == ("complete", "Lumens Rechner", 0)
    assert proof["input"] and proof["output"] and proof["input"] != proof["output"]
    assert runtime.get(base + "/file", params={"path": "made.txt"}).content == b"made\n"
    assert runtime.post(base + "/execution", json={"target": "local"}).status_code == 403


def test_revoked_target_does_not_block_file_access_or_select_a_replacement(runtime):
    base, _ = project(runtime)
    (folder(runtime, base) / ".execution.json").write_text(json.dumps(dict(target="revoked")))
    assert runtime.get(base + "/execution").json() == dict(target="revoked", available=False, mcp=[], items=[])
    assert runtime.post(base + "/jobs", json={"command": "touch forbidden"}).status_code == 409
    assert runtime.put(base + "/file", params={"path": "kept.txt"}, content=b"editable").status_code == 200
    assert runtime.get(base + "/file", params={"path": "kept.txt"}).content == b"editable"


def turn_config(model="prov/m1", **config):
    return {"model": model, "enabled_providers": [model.split("/", 1)[0]],
            "agent": {"lumen-code": {"prompt": "Test instruction"}}, **config}


def start_turn(client, base, session, mode="plan", **config):
    opened = client.post(base + "/open", json={"configuration": turn_config(**config),
                                               "session_id": session, "mode": mode})
    assert opened.status_code == 200, opened.text


def send_turn(client, base, session, text="Hallo", model="prov/m1"):
    import struct
    provider, name = model.split("/", 1)
    reply = client.post(f"{base}/engine/session/{session}/message", json={
        "agent": "lumen-code", "messageID": "msg_" + uuid4().hex,
        "model": {"providerID": provider, "modelID": name}, "parts": [{"type": "text", "text": text}]})
    assert reply.status_code == 200 and reply.headers["content-type"] == "application/vnd.lumen.code-session", reply.text
    a, b = struct.unpack(">QQ", reply.content[:16])
    assert len(reply.content) == 16 + a + b
    answer_id = json.loads(reply.content[16:16+a])
    saved = json.loads(reply.content[16+a:])
    assert saved["info"]["id"] == session
    answer, = [m for m in saved["messages"] if m["id"] == answer_id and m["type"] == "assistant"]
    return json.loads(answer["content"][0]["text"])


def test_the_port_of_a_starting_engine_is_nobody_elses(runtime):
    """A full run on 30.12.2026: another program got the number while the engine still started, and the turn ended."""
    from concurrent.futures import ThreadPoolExecutor
    base, _ = project(runtime)
    session = runtime.post(base + "/engine/session", json={"title": "Port"}).json()["id"]
    offered = set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(start_turn, runtime, base, session, start_seconds=3)
        time.sleep(0.5)  # the engine is starting
        # The system picks among some fourteen thousand numbers: in this many tries it offers every free one.
        for _ in range(200_000):
            with socket.socket() as other:
                other.bind(("127.0.0.1", 0))
                offered.add(other.getsockname()[1])
        opening.result(timeout=20)
    assert send_turn(runtime, base, session)["start"]["scope"]["port"] not in offered


def test_slow_engine_metadata_never_blocks_project_operations(runtime):
    from concurrent.futures import ThreadPoolExecutor
    base, _ = project(runtime)
    slow = runtime.post(base + "/engine/session", json={"title": "slow"}).json()["id"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        # V2 checks the bound session metadata immediately before the prompt.
        start_turn(runtime, base, slow, mode="build")
        waiting = pool.submit(send_turn, runtime, base, slow)
        time.sleep(0.5)
        started = time.monotonic()
        assert runtime.get(base + "/status").json()["mode"] == "build"
        assert runtime.put(base + "/file", params={"path": "a.txt"}, content=b"a").status_code == 200
        assert time.monotonic() - started < 1 and not waiting.done()
        assert waiting.result(timeout=10)["echo"]["text"] == "Hallo"


def test_managed_targets_over_http(runtime):
    assert runtime.get("/ssh-targets").json() == {"items": []}
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(runtime.root / "host")], check=True)
    key = (runtime.root / "host.pub").read_text()
    owner = str(uuid4())
    created = runtime.post("/ssh-targets", json=dict(title="Testrechner", owner=owner, hostname="127.0.0.1", port=22,
                                                     user="builder", root="/srv/builds", host_key=key))
    assert created.status_code == 201, created.text
    row = created.json()
    assert "secret" not in row and row["enabled"] is False and row["public_key"].startswith("ssh-ed25519 ")
    assert runtime.get("/ssh-targets").json()["items"] == [row]
    bad = runtime.post("/ssh-targets", json=dict(title="x"))
    assert (bad.status_code, bad.json()["detail"]) == (422, "Bitte alle Angaben zum Buildrechner ausfüllen.")
    assert runtime.request("DELETE", "/ssh-targets/build-" + "0" * 24, json={"revision": 1}).status_code == 404
    assert runtime.request("DELETE", "/ssh-targets/" + row["id"], json={"revision": 9}).status_code == 422
    assert runtime.request("DELETE", "/ssh-targets/" + row["id"], json={"revision": 1}).json() == {"removed": True}


def test_only_a_turn_starts_an_engine_and_it_names_its_conversation(runtime):
    base, _ = project(runtime)
    refused = runtime.post(base + "/open", json={"configuration": turn_config(), "mode": "build"})
    assert refused.status_code == 500, refused.text
    assert not (folder(runtime, base) / "profiles").exists()


def test_engine_conversations_stay_inside_their_project_and_profile(runtime):
    base, head = project(runtime)
    created = runtime.post(base + "/engine/session", json={"title": "Erstes Gespräch"})
    assert created.status_code == 200, created.text
    session = created.json()["id"]
    opening = {"configuration": turn_config(permission={"edit": "allow"}), "session_id": session, "mode": "plan"}
    opened = runtime.post(base + "/open", json=opening)
    assert opened.status_code == 200, opened.text
    assert opened.json()["head"] == head and opened.json()["preview_port"] > 0
    assert runtime.get(base + "/status").json()["mode"] == "plan"
    assert runtime.put(base + "/file", params={"path": "x"}, content=b"x").status_code == 403
    assert runtime.post(base + "/open", json=opening | {"mode": "review"}).status_code == 422
    assert runtime.post(base + "/open", json=opening | {"directory": "/"}).status_code == 500
    assert [row["id"] for row in runtime.get(base + "/engine/session").json()] == [session]
    assert runtime.get(f"{base}/engine/session/{session}").json()["title"] == "Erstes Gespräch"
    assert runtime.get(base + "/engine/session/ses_unknown").status_code == 404
    start_turn(runtime, base, session)
    with runtime.stream("GET", f"{base}/engine/session/{session}/events", timeout=5) as events:
        assert events.headers["content-type"] == "text/event-stream"
        # The V2 stream invalidates the matching view, never forwards provider data.
        lines = events.iter_lines()
        first = next(line for line in lines if line.startswith("data: "))
        assert json.loads(first[6:]) == {"type": "permission.updated", "properties": {"sessionID": session}}
        assert next(line for line in lines if line.startswith(":")) == ": session"
    pending = runtime.get(base + "/engine/permission", params={"session": session})
    assert pending.json() == [{"id": "perm1", "sessionID": session, "permission": "read", "patterns": ["x"], "metadata": {}}]
    replied = runtime.post(f"{base}/engine/permission/perm1/reply", params={"session": session}, json={"reply": "once"})
    assert replied.json()["body"] == {"decision": "once"}
    assert runtime.post(f"{base}/engine/permission/perm9/reply", params={"session": session}, json={"reply":"once"}).status_code == 404
    answer = send_turn(runtime, base, session)
    assert answer["echo"]["text"] == "Hallo" and answer["path"] == f"/api/session/{session}/prompt"
    assert answer["instruction"] == "Test instruction" and answer["env"]["OPENCODE_DB"] == ":memory:"
    config = answer["config"]
    # Lumen owns these settings: no directory outside the project, no shell of the engine's own.
    assert config["permission"]["external_directory"] == "deny" and config["permission"]["bash"] == "deny"
    assert "shell" not in config and config["plugins"][-1].endswith("/plugins/continuity/")
    assert answer["env"]["LUMEN_CODE_MODE"] == "plan" and answer["env"]["SHELL"] is None
    # The engine never inherits the runtime's own capability.
    assert answer["env"]["LUMEN_CODE_RUNTIME_TOKEN"] is None
    # The isolation request: the profile is the only writable folder, the project read-only outside a build.
    start, folder = answer["start"], base.split("/")[3]
    assert start["root"] == answer["env"]["HOME"] and f"/{folder}/profiles/" in start["root"]
    scope = start["scope"]
    assert scope["read_only"][1].endswith(f"/{folder}/working") and scope["project_paths"] == []
    assert scope["network"] is True and scope["native_pipes"] is True and scope["tool_port"] is None
    assert start["argv"][:2] == ["opencode", "serve"] and str(scope["port"]) == start["argv"][-1]
    for method, path, body, status in (
        ("POST", "/engine/session", {"permission": {}}, 422),
        ("POST", "/engine/session", {"system": "x", "title": "t"}, 422),
        ("POST", f"/engine/session/{session}/share", {}, 403),
        ("POST", f"/engine/session/{session}/init", {}, 403),
        ("POST", f"/engine/session/{session}/message", {"directory": "/"}, 422),
        ("GET", "/engine/config", None, 404),
        ("GET", "/engine", None, 422),
    ):
        assert runtime.request(method, base + path, json=body).status_code == status, path
    assert runtime.get(base + "/engine/session", params={"directory": "/"}).status_code == 422
    # A second conversation gets its own private profile.
    other = runtime.post(base + "/engine/session", json={}).json()["id"]
    start_turn(runtime, base, other)
    second = send_turn(runtime, base, other)
    assert second["env"]["HOME"] != answer["env"]["HOME"]
    assert len(runtime.get(base + "/engine/session", params={"limit": 1}).json()) == 1


def test_a_stored_conversation_is_read_and_continued_under_any_engine_version(runtime):
    """A stored conversation carries the format of its record, not the engine's version: a switch of the engine
    loses none, and after a return the older server reads what was written meanwhile."""
    base, _ = project(runtime)
    session = runtime.post(base + "/engine/session", json={}).json()["id"]
    index = folder(runtime, base) / ".sessions-v2.json"
    records = json.loads(index.read_text())
    records[session]["info"]["version"] = "2.4.6"  # as stored by the servers before this one
    index.write_text(json.dumps(records))
    read = runtime.get(f"{base}/engine/session/{session}")
    assert (read.status_code, read.json().get("version")) == (200, "2.4.6"), read.text
    start_turn(runtime, base, session)
    assert send_turn(runtime, base, session)["echo"]["text"] == "Hallo"
    new = runtime.post(base + "/engine/session", json={}).json()["id"]
    assert json.loads(index.read_text())[new]["info"]["version"] == "2.4.6"


def test_reading_a_conversation_never_takes_the_engine_from_a_starting_turn(runtime):
    """Staging, 10.12.2026: the page reads while a turn starts. The engine the turn opened stays until its answer."""
    from concurrent.futures import ThreadPoolExecutor
    base, _ = project(runtime)
    mine = runtime.post(base + "/engine/session", json={}).json()["id"]
    other = runtime.post(base + "/engine/session", json={"title": "second"}).json()["id"]
    assert mine != other
    held = (409, "OpenCode arbeitet noch in einem anderen Gespräch.")

    def read(session):
        reply = runtime.get(f"{base}/engine/session/{session}/message")
        return reply.status_code, reply.json().get("detail")

    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(runtime.post, base + "/open", json={
            "configuration": turn_config("prov/turn", start_seconds=1.5), "session_id": mine})
        time.sleep(0.5)  # the engine is starting
        assert read(other) == held
        read(mine)  # answered or not yet, but by the same engine
        assert opening.result(timeout=20).status_code == 200
    assert read(other) == held, "and until its prompt arrives"
    read(mine)
    answer = send_turn(runtime, base, mine, model="prov/turn")
    assert answer["config"]["model"] == "prov/turn", "the prompt reaches the engine the turn opened"
    assert read(other) != held, "with the answer the engine is free again"


from test_code_external_execution import AGENTS, ssh_target as ssh_target  # noqa: E402  a real loopback sshd


@pytest.fixture
def ssh_runtime(ssh_target, tmp_path):
    """The service over the folder the SSH fixture prepared; the target file names one owner."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(PATH=os.environ["PATH"], LUMEN_CODE_ROOT=str(tmp_path), LUMEN_CODE_RUNTIME_TOKEN=TOKEN,
               LUMEN_CODE_RUNTIME_PORT=str(port), LUMEN_CODE_SSH_TARGETS=os.environ["LUMEN_CODE_SSH_TARGETS"],
               LUMEN_CODE_AGENT_DIR=str(AGENTS))
    process = subprocess.Popen([os.environ["LUMEN_RUST_TOOL_BINARY"], "code-runtime"], env=env)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": "Bearer " + TOKEN}, timeout=40)
    client.owner = ssh_target.root.parent.name
    deadline = time.monotonic() + 10
    while True:
        try:
            if client.get("/health").status_code == 200:
                break
        except httpx.TransportError:
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
    try:
        yield client
    finally:
        process.terminate()
        assert process.wait(timeout=15) == 0


def finished(client, base, identity):
    deadline = time.monotonic() + 30
    output, offset = "", 0
    while True:
        value = client.get(f"{base}/jobs/{identity}", params={"offset": offset}).json()
        output += value["output"]
        offset = value["offset"]
        if value["exit_code"] is not None and not value["more"]:
            return value, output
        assert time.monotonic() < deadline, value
        time.sleep(0.05)


def test_jobs_run_on_the_selected_target_and_return_verified_results(ssh_runtime, tmp_path):
    client = ssh_runtime
    base = f"/projects/{client.owner}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    selected = client.post(base + "/execution", json={"target": "builder"}).json()
    assert selected["available"] is True and selected["items"] == [dict(id="builder", kind="ssh", title="Test builder", mcp=[])]
    assert "ssh.conf" not in json.dumps(selected)
    assert client.put(base + "/file", params={"path": "input"}, content=b"original").status_code == 200
    ready = client.post(base + "/execution-check", json={"target": "builder"}).json()
    assert ready["ready"] is True and "python3" in ready["tools"]
    started = client.post(base + "/jobs", json={"command": 'printf "live\\n"; cat input > result; exit 7'})
    assert started.status_code == 200, started.text
    identity = started.json()["id"]
    value, output = finished(client, base, identity)
    assert (value["exit_code"], output) == (7, "live\n")
    assert value["evidence"]["state"] == "complete" and value["evidence"]["target"] == "builder"
    assert client.get(base + "/file", params={"path": "result"}).content == b"original"
    assert client.get(f"{base}/jobs/{identity}/log").content == b"live\n"
    assert [row["id"] for row in client.get(base + "/jobs").json()["items"]] == [identity]
    assert client.get(f"{base}/jobs/{'0' * 32}").status_code == 404
    # A Git action is one more job on the target; its output is the action's JSON.
    action = client.post(base + "/git", json={"operation": "inspect"}).json()["id"]
    value, output = finished(client, base, action)
    assert (value["exit_code"], json.loads(output)) == (0, {"available": False})
    assert any(row["title"] == "Git · Repository prüfen" for row in client.get(base + "/jobs").json()["items"])
    assert client.post(base + "/git", json={"operation": "format"}).status_code == 500
    # The same running command is one job; a running job blocks a change of the target.
    slow = client.post(base + "/jobs", json={"command": "sleep 30"}).json()["id"]
    assert client.post(base + "/jobs", json={"command": "sleep 30"}).json()["id"] == slow
    busy = client.post(base + "/execution", json={"target": ""})
    assert (busy.status_code, busy.json()["detail"]) == (409, "Bitte laufende Projektprozesse zuerst beenden.")
    stopped = client.delete(f"{base}/jobs/{slow}").json()
    assert stopped["exit_code"] is not None
    # Back on Lumen's computer.
    assert client.post(base + "/execution", json={"target": ""}).json()["target"] == ""
    value, output = finished(client, base, client.post(base + "/jobs", json={"command": "cat result"}).json()["id"])
    assert (value["exit_code"], output, value["evidence"]["target"]) == (0, "original", "Lumens Rechner")


@pytest.mark.parametrize("configuration", ["{}", '{"builder":{}}'])
def test_a_withdrawn_target_ends_its_jobs_and_never_runs_locally(ssh_runtime, tmp_path, configuration):
    client = ssh_runtime
    base = f"/projects/{client.owner}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
    slow = client.post(base + "/jobs", json={"command": "printf partial > output; printf started; sleep 60; printf BAD > output"}).json()["id"]
    deadline = time.monotonic() + 15
    while "started" not in client.get(f"{base}/jobs/{slow}").json()["output"]:
        assert time.monotonic() < deadline
        time.sleep(0.1)
    (tmp_path / "targets.json").write_text(configuration)
    deadline = time.monotonic() + 15
    while client.get(base + "/status").json().get("execution", {}).get("available"):
        assert time.monotonic() < deadline
        time.sleep(0.1)
    gone = client.post(base + "/jobs", json={"command": "true"})
    assert (gone.status_code, gone.json()["detail"]) == (409, "Das gewählte Ausführungsziel ist nicht mehr freigegeben.")
    assert not list((tmp_path / "remote").glob("*/working/never"))
    # The ended job still returns what it wrote before.
    assert client.get(f"{base}/jobs/{slow}").status_code == 409
    deadline = time.monotonic() + 5
    while client.get(base + "/file", params={"path": "output"}).status_code != 200:
        assert time.monotonic() < deadline, "partial result was not returned"
        time.sleep(0.1)
    assert client.get(base + "/file", params={"path": "output"}).content == b"partial"


def test_readiness_check_reports_only_the_target_and_refuses_what_is_not_safe(ssh_runtime, tmp_path):
    client = ssh_runtime
    base = f"/projects/{client.owner}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    ready = client.post(base + "/execution-check", json={"target": "builder"}).json()
    assert ready["ready"] is True and all(ready["checks"].values()) and ready["free_bytes"] > 0
    assert "python3" in ready["tools"] and "PRIVATE KEY" not in json.dumps(ready)
    assert list((tmp_path / "remote").iterdir()) == []
    # A build folder other users can read is reported, not used.
    (tmp_path / "remote").chmod(0o755)
    shared = client.post(base + "/execution-check", json={"target": "builder"}).json()
    assert shared["ready"] is False and shared["checks"]["private"] is False
    (tmp_path / "remote").chmod(0o700)
    # Another owner's project never reaches the target; an unknown host key is refused.
    foreign = f"/projects/{uuid4()}/{uuid4()}"
    assert client.post(foreign + "/create").status_code == 200
    refused = client.post(foreign + "/execution-check", json={"target": "builder"})
    # The reason stays in the runtime; the reply carries only the generic text.
    assert (refused.status_code, refused.json()) == (500, {"detail": "Der Projektvorgang wurde nicht abgeschlossen."})
    assert client.get(foreign + "/execution").json()["items"] == []
    (tmp_path / "known_hosts").write_text("")
    assert client.post(base + "/execution-check", json={"target": "builder"}).status_code == 500


def test_no_engine_has_a_way_of_its_own_to_the_target(ssh_target, monkeypatch, tmp_path):
    from code_runtime_native import runtime as native
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    base = f"/projects/{ssh_target.root.parent.name}/{uuid4()}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with native(tmp_path, port=port, engine=False) as service:
        client = service.client
        assert client.post(base + "/create").status_code == 200
        assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
        session = client.post(base + "/engine/session", json={}).json()["id"]
        start_turn(client, base, session, mode="plan")
        sessions = {"plan": session}
        # Even with a target selected: commands reach it through `lumen_computer_run` only, never from the engine.
        for mode in ("plan", "build"):
            if mode not in sessions:
                sessions[mode] = client.post(base + "/engine/session", json={}).json()["id"]
                start_turn(client, base, sessions[mode], mode=mode)
            answer = send_turn(client, base, sessions[mode])
            env, config = answer["env"], answer["config"]
            assert env["LUMEN_CODE_MODE"] == mode and env["SHELL"] is None
            assert env["LUMEN_CODE_WORKLOAD_URL"] is None and env["LUMEN_CODE_WORKLOAD_TOKEN"] is None
            assert "shell" not in config and config["permission"]["bash"] == "deny"
            assert answer["start"]["scope"]["tool_port"] is None
    assert not list((tmp_path / "remote").glob("*/working/BAD"))
    assert not (tmp_path / base.split("/")[2] / base.split("/")[3] / "working" / "BAD").exists()


def test_managed_target_is_checked_released_used_and_removed(ssh_target, monkeypatch, tmp_path):
    """A target stored through the service, with its key only in memory and no static target file."""
    import getpass
    import re
    from code_runtime_native import runtime as native
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    monkeypatch.delenv("LUMEN_CODE_SSH_TARGETS")
    sshd = int(re.search(r"Port (\d+)", (tmp_path / "ssh.conf").read_text())[1])
    owner = ssh_target.root.parent.name
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with native(tmp_path, port=port) as service:
        client = service.client
        row = client.post("/ssh-targets", json=dict(title="Job target", owner=owner, hostname="127.0.0.1", port=sshd,
                                                    user=getpass.getuser(), root=str(tmp_path / "remote"),
                                                    host_key=(tmp_path / "host.pub").read_text())).json()
        target = "/ssh-targets/" + row["id"]
        base, foreign = f"/projects/{owner}/{uuid4()}", f"/projects/{uuid4()}/{uuid4()}"
        assert client.post(base + "/create").status_code == 200 and client.post(foreign + "/create").status_code == 200
        assert client.post(base + "/execution", json={"target": row["id"]}).status_code == 403
        # The build machine does not know the key yet: the check fails and releases nothing.
        assert client.post(target + "/activate", json={"revision": 1}).status_code == 422
        assert client.get("/ssh-targets").json()["items"][0]["enabled"] is False
        with (tmp_path / "identity.pub").open("a") as keys:
            keys.write("\n" + row["public_key"] + "\n")
        active = client.post(target + "/activate", json={"revision": 1}).json()
        assert active["report"]["ready"] is True and active["target"]["enabled"] is True and active["target"]["revision"] == 2
        assert "PRIVATE KEY" not in json.dumps(active)
        # Released for its owner only.
        assert client.post(foreign + "/execution", json={"target": row["id"]}).status_code == 403
        assert client.post(base + "/execution", json={"target": row["id"]}).json()["available"] is True
        # While a job runs, its SSH process reads the key from a RAM file of the runtime; a project's own
        # sandbox (the engine launcher) cannot open it.
        slow = client.post(base + "/jobs", json={"command": "printf go; sleep 30"}).json()["id"]
        deadline = time.monotonic() + 15
        while "go" not in client.get(f"{base}/jobs/{slow}").json()["output"]:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        lines = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout.splitlines()
        config = next(line.split(" -F ")[1].split()[0] for line in lines if line.startswith("ssh ") and " -F /proc/" in line)
        own = tmp_path / "sandboxed"
        own.mkdir()
        probe = (f"from server.sandbox import restrict\nimport sys\nrestrict({str(own)!r},sys.executable,0,network=False)\n"
                 f"try:open({config!r}).read()\nexcept PermissionError:print('denied')\nelse:raise AssertionError('key readable')\n")
        sandboxed = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, close_fds=True)
        assert sandboxed.stdout.strip() == "denied", sandboxed.stderr
        assert client.delete(f"{base}/jobs/{slow}").json()["exit_code"] is not None
        command = 'test -z "$LUMEN_CODE_RUNTIME_TOKEN" && printf safe > result.txt && printf complete'
        started = client.post(base + "/jobs", json={"command": command}).json()["id"]
        value, output = finished(client, base, started)
        assert (value["exit_code"], output) == (0, "complete")
        assert client.get(base + "/file", params={"path": "result.txt"}).content == b"safe"
        assert client.request("DELETE", target, json={"revision": 1}).status_code == 422
        current = client.get("/ssh-targets").json()["items"][0]["revision"]
        assert client.request("DELETE", target, json={"revision": current}).json() == {"removed": True}
        deadline = time.monotonic() + 15
        while client.get(base + "/status").json().get("execution", {}).get("available"):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert client.post(base + "/jobs", json={"command": "true"}).status_code == 409


@pytest.mark.parametrize("receipt_lost", [False, True])
def test_a_restarted_runtime_reopens_jobs_without_running_them_again(ssh_target, monkeypatch, tmp_path, receipt_lost):
    from code_runtime_native import runtime as native
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    owner = ssh_target.root.parent.name
    base = f"/projects/{owner}/{uuid4()}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with native(tmp_path, port=port) as first:
        client = first.client
        assert client.post(base + "/create").status_code == 200
        assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
        identity = client.post(base + "/jobs", json={"command": "printf once >> count"}).json()["id"]
        assert finished(client, base, identity)[0]["exit_code"] == 0
    receipt = tmp_path / base.split("/")[2] / base.split("/")[3] / "jobs" / "build" / (identity + ".receipt.json")
    if receipt_lost:
        # The final receipt never arrived: the job must not count as a success.
        receipt.write_text(json.dumps({"state": "running", "target": "builder"}))
    with native(tmp_path, port=port) as second:
        client = second.client
        row = client.get(base + "/jobs").json()["items"][0]
        # A title comes only from the runtime's own jobs (Git actions), never from the request.
        assert row["id"] == identity and row["command"] == "printf once >> count" and row["title"] is None
        if receipt_lost:
            assert row["exit_code"] == 125 and row["evidence"]["state"] == "interrupted"
        else:
            assert row["exit_code"] == 0
        assert client.get(base + "/file", params={"path": "count"}).content == b"once"


def test_job_receipts_match_their_input_and_report_the_result(ssh_runtime):
    client = ssh_runtime
    base = f"/projects/{client.owner}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
    assert client.put(base + "/file", params={"path": "input.txt"}, content=b"verified input").status_code == 200
    before = client.get(base + "/evidence").json()["current"]
    for command, expected in (("test -f input.txt", 0), ("exit 7", 7), ("printf changed > input.txt", 0)):
        value, _ = finished(client, base, client.post(base + "/jobs", json={"command": command}).json()["id"])
        evidence = value["evidence"]
        assert evidence["input"] == before and evidence["target"] == "builder" and evidence["state"] == "complete"
        assert evidence["exit_code"] == expected == value["exit_code"]
    after = client.get(base + "/evidence").json()["current"]
    assert after != before and evidence["output"] == after
    assert client.get(base + "/jobs").json()["items"][0]["evidence"]["exit_code"] == 0


def test_identical_sources_and_dependencies_are_not_transferred_twice(ssh_runtime, tmp_path):
    client = ssh_runtime
    base = f"/projects/{client.owner}/{uuid4()}"
    assert client.post(base + "/create").status_code == 200
    assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
    for path, content in (("large.bin", b"12345678" * (256 * 1024)), ("package-lock.json", b'{"version":1}'),
                          ("remove.txt", b"delete later")):
        assert client.put(base + "/file", params={"path": path}, content=content).status_code == 200

    def run(command):
        value, output = finished(client, base, client.post(base + "/jobs", json={"command": command}).json()["id"])
        assert value["exit_code"] == 0, output
        return value["evidence"]

    first = run("mkdir -p node_modules/test; head -c 1048576 /dev/zero > node_modules/test/data")
    second = run("test -s node_modules/test/data; test -s large.bin")
    assert first["uploaded_bytes"] > 2 * 1024 * 1024 and first["downloaded_bytes"] > 1024 * 1024
    assert second["cache_reused"] and second["uploaded_bytes"] < 20000 and second["downloaded_bytes"] < 20000
    # The engine edits the working folder directly.
    working = tmp_path / base.split("/")[2] / base.split("/")[3] / "working"
    (working / "package-lock.json").write_text('{"version":2}')
    (working / "remove.txt").unlink()
    (working / "new.bin").write_bytes(b"\0changed binary")
    third = run('test ! -f remove.txt; grep -q "2" package-lock.json; test -s new.bin; test -s node_modules/test/data')
    assert third["uploaded_bytes"] < 30000 and third["input"] != second["input"]


def test_stdio_programs_are_opt_in_reach_a_real_mcp_server_and_close_when_withdrawn(ssh_target, monkeypatch, tmp_path):
    """The Rust MCP client over SSH to a real MCP server built with the official SDK."""
    from code_runtime_native import runtime as native
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", TOKEN)
    program = tmp_path / "mcp_server.py"
    program.write_text("""import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
async def tools(ctx, params):
    return types.ListToolsResult(tools=[types.Tool(name='echo',inputSchema={'type':'object'})])
async def call(ctx, params):
    return types.CallToolResult(content=[types.TextContent(type='text',text=params.arguments['text'])])
async def main():
    s=Server('synthetic',on_list_tools=tools,on_call_tool=call)
    async with stdio_server() as (r,w):await s.run(r,w,s.create_initialization_options())
anyio.run(main)
""")
    config = tmp_path / "targets.json"
    targets = json.loads(config.read_text())
    targets["builder"]["mcp"] = {"echo": dict(title="Synthetic echo", command=[sys.executable, str(program)])}
    config.write_text(json.dumps(targets))
    base = f"/projects/{ssh_target.root.parent.name}/{uuid4()}"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with native(tmp_path, port=port, engine=False) as service:
        client = service.client
        assert client.post(base + "/create").status_code == 200
        assert client.post(base + "/execution", json={"target": "builder"}).json()["available"] is True
        # Programs on the target serve a conversation that builds; a planning one never reaches them.
        assert client.post(base + "/mode", json={"mode": "build"}).status_code == 200
        listed = client.get(base + "/stdio").json()
        assert listed["names"] == []
        binding = str(uuid4())
        refused = client.post(f"{base}/stdio/{binding}/echo", json={"fingerprint": listed["fingerprint"], "method": "tools/list", "params": {}})
        assert (refused.status_code, refused.json()) == (500, {"detail": "Der Projektvorgang wurde nicht abgeschlossen."})
        # Selecting the program is the opt-in; only then does the runtime reach it.
        assert client.post(base + "/execution", json={"target": "builder", "mcp": ["echo"]}).status_code == 200
        selected = client.get(base + "/stdio").json()
        assert selected["names"] == ["echo"]
        call = lambda method, params: client.post(f"{base}/stdio/{binding}/echo", json={  # noqa: E731
            "fingerprint": selected["fingerprint"], "method": method, "params": params})
        tools = call("tools/list", {})
        assert tools.status_code == 200, tools.text
        assert tools.json()["tools"][0]["name"] == "echo"
        answer = call("tools/call", {"name": "echo", "arguments": {"text": "synthetic result"}}).json()
        assert answer["content"][0]["text"] == "synthetic result"
        assert client.post(f"{base}/stdio/{binding}/keepalive", json={"fingerprint": selected["fingerprint"]}).status_code == 200
        # Withdrawing the selection closes the program; the old fingerprint opens nothing.
        assert client.post(base + "/execution", json={"target": "builder", "mcp": []}).status_code == 200
        assert call("tools/list", {}).status_code == 500
        assert client.delete(f"{base}/stdio/{binding}").json() == {}
    lines = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    assert str(program) not in lines


def test_the_engine_uses_only_the_bundled_plugin_and_keeps_the_model_choice(runtime):
    from pathlib import Path
    base, _ = project(runtime)
    session = runtime.post(base + "/engine/session", json={}).json()["id"]
    # A turn opens the engine with its own settings for its conversation.
    model = "selected-provider/selected-model"
    start_turn(runtime, base, session, model=model, plugin=["hostile-project-plugin"], plugins=["other"])
    config = send_turn(runtime, base, session, model=model)["config"]
    assert "plugin" not in config and config["plugins"] == [
        "-opencode.provider.ollama", "-opencode.provider.lmstudio", "-opencode.provider.vllm",
        "-opencode.tools", "-opencode.mcp.skill", "-opencode.tool.cross-session", "-opencode.provider.claude-context-caps",
        "-opencode.provider.openai-context-caps", "file:///runner/plugins/continuity/"]
    # No turn has the engine's subagents (`permission` of the turn), so nothing is set for them.
    assert "experimental" not in config
    assert config["model"] == "selected-provider/selected-model"
    assert config["permission"]["external_directory"] == "deny" and config["permission"]["bash"] == "deny"
    assert "COPY rust/shared/engine/src/lumen-continuity-v2.mjs /runner/plugins/continuity/index.mjs" in (
        Path(__file__).parents[1] / "deploy/Dockerfile.code-runtime").read_text()


@pytest.mark.parametrize("fault", ["missing", "inactive", "wrong_source"])
def test_unavailable_or_changed_v2_plugin_never_receives_a_turn(runtime, fault):
    base, _ = project(runtime)
    session = runtime.post(base + "/engine/session", json={}).json()["id"]
    response = runtime.post(base + "/open", json={
        "configuration": turn_config(plugin_fault=fault), "session_id": session})
    assert response.status_code == 503, response.text
    assert "OpenCode" in response.json()["detail"]
    assert runtime.post(f"{base}/engine/session/{session}/message", json={"agent": "lumen-code"}).status_code == 409


def test_the_engine_starts_without_stale_packages_and_follows_no_link(runtime, tmp_path):
    """The engine may write its synthetic profile, but not persist configuration across starts."""
    import shutil
    from pathlib import Path
    base, _ = project(runtime)
    session = runtime.post(base + "/engine/session", json={}).json()["id"]
    expected = {"package.json": None, "package-lock.json": None, "node_modules": None}
    outside, elsewhere = tmp_path / "outside", tmp_path / "elsewhere"
    outside.mkdir()
    for name in ("package.json", "package-lock.json"):
        (outside / name).write_text("kept")

    def start(number):
        """The next start of the conversation's engine, as the recorded profile of the new process shows it."""
        model = f"prov/m{number}"
        start_turn(runtime, base, session, model=model)
        return send_turn(runtime, base, session, model=model)

    def linked_files(profile):
        for name in ("package.json", "package-lock.json"):
            (profile / "config/opencode" / name).symlink_to(outside / name)
        # What an engine that found no packages installed itself.
        (profile / "config/opencode/node_modules").mkdir()
        (profile / "config/opencode/node_modules/old").write_text("installed")

    def linked_folder(name):
        def plant(profile):
            shutil.rmtree(profile / name)
            elsewhere.mkdir(exist_ok=True)
            (profile / name).symlink_to(elsewhere)
        return plant

    first = start(1)
    assert first["profile"] == expected
    profile = Path(first["env"]["HOME"])
    persistent = profile / "data" / "history-marker"
    persistent.parent.mkdir(exist_ok=True)
    persistent.write_text("kept")
    assert start(2)["profile"] == expected  # a restart finds everything in place
    for number, plant in enumerate((linked_files, linked_folder("config/opencode"), linked_folder("config")), 3):
        (profile / "config/opencode").mkdir(parents=True, exist_ok=True)
        plant(profile)
        assert start(number)["profile"] == expected
        assert [path.read_text() for path in sorted(outside.iterdir())] == ["kept", "kept"]
        assert not elsewhere.exists() or not list(elsewhere.iterdir())
        assert not (profile / "config").is_symlink() and not (profile / "config/opencode").is_symlink()
        assert not (profile / "config/opencode/node_modules").exists()
        assert persistent.read_text() == "kept"


def test_the_images_package_the_same_verified_engine_without_an_sdk_install():
    from pathlib import Path
    deploy = Path(__file__).parents[1] / "deploy"
    assert not (deploy / "engine-sdk" / "package.json").exists()
    assert not (deploy / "engine-sdk" / "package-lock.json").exists()
    recipes = []
    for name in ("Dockerfile", "Dockerfile.code-runtime"):
        text = (deploy / name).read_text()
        assert "lumen-engine-sdk" not in text and "deploy/engine-sdk" not in text
        assert "COPY --from=engine-build /engine-output/opencode /usr/local/bin/opencode" in text
        recipe = text.split(" AS engine-build\n")[1].split("\nFROM ")[0]
        assert "COPY licenses/opencode/" in recipe and "--notices /engine-notices" in recipe
        recipes.append(recipe)
    assert recipes[0] == recipes[1]


def test_a_whole_folder_with_its_own_git_folder_imports_and_exports(runtime):
    base = f"/projects/{uuid4()}/{uuid4()}"
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in (("index.html", b'<script type="module" src="/src/main.js"></script>'),
                           ("src/main.js", b'document.body.textContent="Whole app"'),
                           (".git/config", b"[core]\nrepositoryformatversion = 0\n")):
            item = tarfile.TarInfo(name)
            item.size, item.mode = len(data), 0o755
            archive.addfile(item, io.BytesIO(data))
        item = tarfile.TarInfo("empty")
        item.type = tarfile.DIRTYPE
        archive.addfile(item)
    imported = runtime.post(base + "/import", content=stream.getvalue(), headers={"Content-Type": "application/x-tar"})
    assert imported.status_code == 200, imported.text
    exported = runtime.get(base + "/export")
    assert exported.status_code == 200, exported.text
    with tarfile.open(fileobj=io.BytesIO(exported.content)) as archive:
        assert archive.extractfile(".git/config").read().startswith(b"[core]")
        assert archive.extractfile("src/main.js").read() == b'document.body.textContent="Whole app"'
        # A folder the archive marked unreadable stays usable for the runtime and is exported.
        assert archive.getmember("empty").isdir()
