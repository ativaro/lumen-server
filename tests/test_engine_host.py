"""Native OpenCode host tests use the existing synthetic executable and real OS sandbox."""

import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time
from uuid import uuid4

import pytest

from test_rust_provider_models import runtime as runtime
from test_rust_api import rust_server as rust_server


def host(runtime, monkeypatch, *, native=None, vision=False, parent=None, user=None):
    client, root = runtime
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(Path(__file__).parents[1] / "server/skills"))
    process = subprocess.Popen(
        [os.environ["LUMEN_RUST_TOOL_BINARY"], "engine-start"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    process.stdin.write(
        json.dumps(
            dict(
                parent=os.getpid() if parent is None else parent,
                user=str(user or uuid4()),
                config=dict(provider="fixture", model="fixture/one", api_key="private-engine-test"),
                runtime=dict(native=native, vision=vision),
            )
        ).encode()
        + b"\n"
    )
    process.stdin.flush()
    with selectors.DefaultSelector() as ready:
        ready.register(process.stdout, selectors.EVENT_READ)
        assert ready.select(8), "Native host did not answer"
    raw = process.stdout.readline()
    assert b"private-engine-test" not in raw
    return process, json.loads(raw), root


def stopped(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()[0] == "Z"
    except FileNotFoundError:
        return True


@pytest.mark.parametrize("kind", ["normal", "native", "learning", "vision"])
def test_native_engine_host_builds_exact_private_profile_and_reaps(runtime, monkeypatch, kind):
    native = None
    if kind in ("native", "learning"):
        native = dict(
            url="http://127.0.0.1:39127/mcp",
            port=39127,
            token="private-tool-test",
            learning=kind == "learning",
        )
    process, value, root = host(runtime, monkeypatch, native=native, vision=kind == "vision")
    try:
        assert "ready" in value, value
        paths = list(root.rglob("environment.json"))
        assert len(paths) == 1
        env = json.loads(paths[0].read_text())
        assert not any(k.startswith("LUMEN_") for k in env)
        cfg = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        assert cfg["model"] == "fixture/one"
        assert cfg["provider"]["fixture"]["options"]["apiKey"] == "private-engine-test"
        if native:
            names = json.loads((Path(__file__).parents[1] / "server/native_skills.json").read_text())[
                "learning" if kind == "learning" else "normal"
            ]
            for name in names:
                assert cfg["permission"]["skill"][name] == "allow"
                assert (paths[0].parent / "config/opencode/skills" / name / "SKILL.md").is_file()
            assert cfg["mcp"]["lumen"]["headers"]["Authorization"] == "Bearer private-tool-test"
        elif kind == "vision":
            assert cfg["provider"]["fixture"]["models"]["one"]["modalities"]["input"] == ["text", "image"]
        else:
            assert cfg["permission"] == {"*": "deny"}
        pid = int(paths[0].with_name("pid").read_text())
    finally:
        process.terminate()
        process.wait(timeout=8)
    assert stopped(pid)
    assert not list(root.rglob("environment.json"))
    assert process.returncode == 0 and not process.stderr.read()


def test_native_engine_host_rejects_unbound_parent_before_process_start(runtime, monkeypatch):
    process, value, root = host(runtime, monkeypatch, parent=-1)
    process.wait(timeout=2)
    assert "error" in value and not list(root.rglob("environment.json"))


def test_native_engine_child_exits_when_host_is_killed(runtime, monkeypatch):
    process, value, root = host(runtime, monkeypatch)
    assert "ready" in value, value
    paths = list(root.rglob("environment.json"))
    pid = int(paths[0].with_name("pid").read_text())
    process.send_signal(signal.SIGKILL)
    process.wait(timeout=2)
    until = time.monotonic() + 2
    while not stopped(pid):
        assert time.monotonic() < until, "Orphan OpenCode process survived its native host"
        time.sleep(0.02)


def test_packaged_learning_skill_matches_shared_desktop_contract():
    from server.memory_agent import SKILL
    assert (Path(__file__).parents[1]/'server/skills/lumen-memory-learning/SKILL.md').read_text()==SKILL


def test_native_engine_rejects_linked_account_before_writing(runtime,monkeypatch,tmp_path):
    _,root=runtime
    user=uuid4()
    account=root/'engines'/str(user)
    account.mkdir(parents=True)
    outside=tmp_path/'outside'
    outside.mkdir()
    (account/'account').symlink_to(outside,target_is_directory=True)
    process,value,_=host(runtime,monkeypatch,user=user)
    process.wait(timeout=3)
    assert 'error' in value
    assert list(outside.iterdir())==[]


def test_worker_uses_native_start_and_response_transport(runtime,monkeypatch):
    from server import engine
    from test_auth import account
    _,root=runtime
    _,user=account()
    monkeypatch.setattr(engine,'_processes',{})
    monkeypatch.setattr(engine,'_pending',{})
    engine.store_provider(user['id'],dict(provider='worker',model='worker/one',api_key='private-worker-test'))
    task=dict(id=uuid4(),actor_id=user['id'],title='Worker test',prompt='Native worker acceptance',_ephemeral=True)
    try:
        assert engine.respond(task,'',lambda:None)=='OK'
        assert len(engine._processes)==1
        host=next(iter(engine._processes.values()))[0]
        assert Path(host.args[0]).name=='lumen-backend' and host.args[1]=='engine-start'
        assert list(root.rglob('environment.json'))
    finally:
        engine._retire(lambda _:True)
    assert not list(root.rglob('environment.json'))


def test_native_host_preserves_isolation_failure_and_cleans_profile(runtime,monkeypatch,tmp_path):
    launcher=tmp_path/'unavailable-sandbox.py'
    launcher.write_text('raise SystemExit(126)\n')
    monkeypatch.setenv('LUMEN_ENGINE_SANDBOX',str(launcher))
    process,value,root=host(runtime,monkeypatch)
    process.wait(timeout=3)
    assert 'Engine-Isolation' in value['error']['detail']
    assert not list(root.rglob('pid'))


def test_worker_reaps_failed_sdk_start(runtime,monkeypatch,engine_sdk):
    from server import engine
    _,root=runtime
    monkeypatch.setattr(engine,'_processes',{})
    monkeypatch.setattr(engine,'_pending',{})
    (engine_sdk/'package.json').write_text('null')
    with pytest.raises(RuntimeError):
        engine.engine(uuid4(),candidate=dict(provider='fixture',model='fixture/one'))
    assert not engine._processes and not engine._pending
    assert not list(root.rglob('environment.json'))
