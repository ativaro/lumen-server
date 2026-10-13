import importlib.util
import hashlib
import io
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from uuid import uuid4

import pytest

spec = importlib.util.spec_from_file_location(
    "lumen_connect", Path(__file__).parents[1] / "desktop/lumen_connect.py"
)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


def test_disconnect_waits_for_server_and_preserves_originals_and_retry(monkeypatch, tmp_path):
    import json
    config = dict(server="https://example.invalid", device_id=str(uuid4()), token="synthetic")
    monkeypatch.setattr(client, "ROOT", tmp_path)
    monkeypatch.setattr(client, "CONFIG", tmp_path / "connection.json")
    client.save_private(client.CONFIG, json.dumps(config))
    original = tmp_path / "local-original"
    original.write_bytes(b"keep")
    calls = []

    def request(config, path, body):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("response lost")
        return dict(ok=True, device_id=config["device_id"])

    monkeypatch.setattr(client, "request", request)
    with pytest.raises(OSError):
        client.disconnect(config)
    assert client.read_config() == config
    assert not list(tmp_path.glob("disconnected-*.json"))
    client.disconnect(config)
    assert not client.CONFIG.exists()
    assert json.loads(next(tmp_path.glob("disconnected-*.json")).read_text()) == config
    assert original.read_bytes() == b"keep"
    changed = dict(config, device_id=str(uuid4()))
    client.save_private(client.CONFIG, json.dumps(changed))
    with pytest.raises(ValueError, match="geändert"):
        client.disconnect(config)
    assert len(calls) == 2 and client.read_config() == changed


def test_native_link_is_bounded_and_has_no_credential_or_url_ambiguity():
    query = {"server": "https://localhost:18443", "id": str(uuid4()), "code": "x" * 43}
    link = "lumen-server://pair?" + urlencode(query)
    config, body = client.parse_pairing_uri(link)
    assert config["server"] == query["server"] and body["id"] == query["id"]
    for invalid in [
        link + "&id=" + query["id"],
        link + "#fragment",
        link.replace("://pair?", "://run?"),
        "lumen-server://pair?" + urlencode({**query, "server": "http://localhost"}),
        "lumen-server://pair?" + urlencode({**query, "server": "https://user:secret@localhost"}),
        "lumen-server://pair?" + urlencode({**query, "server": "https://localhost/path"}),
        "lumen-server://pair?" + urlencode({**query, "server": "https://localhost:invalid"}),
    ]:
        with pytest.raises(ValueError):
            client.parse_pairing_uri(invalid)


def test_device_credentials_are_never_forwarded_on_redirect():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/leaked")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(HTTPError) as error:
            client.request(
                {"server": f"http://127.0.0.1:{server.server_port}", "token": "synthetic-token"}, "/redirect"
            )
        assert error.value.code == 302 and received == ["/redirect"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_interrupted_artifact_copy_never_replaces_an_existing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    monkeypatch.setattr(client, "tls_context", lambda _: None)
    action = dict(
        id=str(uuid4()),
        file_id=str(uuid4()),
        revision=1,
        mime="text/plain",
        size=5,
        sha256=hashlib.sha256(b"hello").hexdigest(),
    )
    folder = tmp_path / "received"
    folder.mkdir()
    target = folder / (action["file_id"] + ".txt")
    target.write_bytes(b"previous verified copy")
    states = []

    def request(config, path, body=None):
        states.append(body["state"] if body else None)
        return {"revision": 2}

    class Interrupted(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise ConnectionResetError("Synthetic transfer interruption")
            return super().read(2)

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(
        client.urllib.request,
        "build_opener",
        lambda *args: SimpleNamespace(open=lambda *a, **k: Interrupted(b"hello")),
    )
    with pytest.raises(ConnectionResetError):
        client.receive_artifact({"server": "https://example.test", "token": "synthetic"}, action)
    assert states == ["claimed", "failed"]
    assert list(folder.iterdir()) == [target] and target.read_bytes() == b"previous verified copy"


def test_vault_background_poll_requires_opt_in_and_no_ui(monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(
        client.subprocess, "run", lambda *a, **k: calls.append((a, k)) or SimpleNamespace(returncode=0)
    )
    client.sync_vault()
    assert not calls
    root = tmp_path / "lumen-vault-lab"
    root.mkdir(mode=0o700)
    (root / "sync-auto.json").write_text("{}")
    helper = tmp_path / "lumen/files/vault_sync.py"
    helper.parent.mkdir(parents=True)
    helper.touch()
    client.sync_vault()
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == [client.sys.executable, str(helper)]
    assert json.loads(kwargs["input"]) == {"op": "auto-poll", "root": str(root)}
    assert kwargs["timeout"] == 45


def test_wake_packet_is_fixed_and_bound_to_one_connected_network(monkeypatch):
    import json
    from unittest.mock import MagicMock

    profile = dict(mac="02:11:22:33:44:55", broadcast="192.168.150.255")
    network = [
        dict(
            flags=["UP", "BROADCAST"],
            addr_info=[
                dict(family="inet", local="192.168.150.2", prefixlen=24, broadcast=profile["broadcast"])
            ],
        )
    ]
    monkeypatch.setattr(client.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps(network)))
    sender = MagicMock()
    sender.__enter__.return_value = sender
    sender.sendto.return_value = 102
    factory = MagicMock(return_value=sender)
    monkeypatch.setattr(client.socket, "socket", factory)
    client.send_wake_packet(profile)
    sender.bind.assert_called_once_with(("192.168.150.2", 0))
    sender.sendto.assert_called_once_with(
        b"\xff" * 6 + bytes.fromhex("021122334455") * 16, ("192.168.150.255", 9)
    )
    factory.reset_mock()
    for invalid in (
        None,
        {**profile, "mac": 3},
        {**profile, "broadcast": "10.0.0.255"},
        {**profile, "mac": "ff:ff:ff:ff:ff:ff"},
        {**profile, "mac": "00:00:00:00:00:00"},
    ):
        with pytest.raises(ValueError):
            client.send_wake_packet(invalid)
    factory.assert_not_called()


def test_wake_request_never_resends_after_lost_completion(monkeypatch, tmp_path):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    identity = str(uuid4())
    calls = []
    sent = []

    def request(config, path, body=None):
        calls.append(body)
        if path == "/bridge/actions":
            return [dict(id=identity, app="wake")]
        if body and body["state"] == "completed":
            raise OSError("synthetic lost receipt")
        claimed = any(b and b.get("state") == "claimed" for b in calls)
        return dict(
            app="wake",
            state="claimed" if claimed else "pending",
            revision=2 if claimed else 1,
            wake_profile={},
        )

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(client, "send_wake_packet", lambda p: sent.append(p))
    client.desktop_requests({})
    client.desktop_requests({})
    assert len(sent) == 1
    assert not any(body and body.get("state") == "failed" for body in calls)


def test_management_uses_fixed_services_and_never_repeats_lost_completion(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append(args)
        return SimpleNamespace(stdout="active\n", returncode=0)

    monkeypatch.setattr(client.subprocess, "run", run)
    result = client.management_result({"operation": "restart-watch"})
    assert result["services"]["lumen-watch.service"] == "active"
    assert calls[0] == ["systemctl", "--user", "restart", "lumen-watch.service"]
    with pytest.raises(ValueError):
        client.management_result({"operation": "restart; rm -rf"})
    state = {"app": "management", "state": "pending", "revision": 1, "management": {"operation": "services"}}
    executions = []

    def request(config, path, body=None):
        if path == "/bridge/me":
            return {"capabilities": ["desktop", "manage"]}
        if body:
            if body["state"] == "completed":
                raise OSError("Lost completion")
            state.update(state=body["state"], revision=state["revision"] + 1)
        return dict(state)

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(
        client, "check_services", lambda report=None: executions.append("services") or {"operation": "services"}
    )
    with pytest.raises(OSError):
        client.management_request({}, "synthetic")
    with pytest.raises(ValueError):
        client.management_request({}, "synthetic")
    assert len(executions) == 1


def test_unattended_snapshot_requires_bound_local_and_current_remote_consent(tmp_path, monkeypatch):
    import json

    config = dict(server="https://server.example", device_id=str(uuid4()), token="test-device-key")
    path = tmp_path / "connection.json"
    monkeypatch.setattr(client, "CONFIG", path)
    client.save_private(path, json.dumps(config))
    calls = []
    rights = ["desktop", "system_read"]

    def request(cfg, route, body=None):
        calls.append((route, body))
        if route == "/bridge/me":
            return {"capabilities": rights}
        if body and body.get("state") == "claimed":
            return {"revision": 2}
        return {"app": "system_snapshot", "state": "pending", "revision": 1}

    monkeypatch.setattr(client, "request", request)
    monkeypatch.setattr(client, "system_snapshot", lambda: {"cores": 4})
    with pytest.raises(ValueError):
        client.snapshot_request(config, "snapshot")
    assert calls == []
    client.initialize_system_access(config)
    assert client.system_access_allowed(config)
    client.snapshot_request(config, "snapshot")
    assert calls[-1][1]["state"] == "completed"
    # Existing version-1 approvals stay compatible.
    config["system_access"] = dict(server=config["server"], device_id=config["device_id"], version=1)
    client.save_private(path, json.dumps(config))
    client.snapshot_request(config, "snapshot")
    assert calls[-1][1]["state"] == "completed"
    assert not client.system_access_allowed({**config, "device_id": str(uuid4())})
    calls.clear()

    def withdraw_during_measurement():
        rights.remove("system_read")
        return {"cores": 4}

    monkeypatch.setattr(client, "system_snapshot", withdraw_during_measurement)
    with pytest.raises(ValueError):
        client.snapshot_request(config, "snapshot")
    assert not any(body and body.get("state") == "completed" for _, body in calls)


def test_system_access_defaults_once_and_keeps_offline_opt_out(tmp_path, monkeypatch):
    import json

    config = dict(server="https://server.example", device_id=str(uuid4()), token="test-device-key")
    path = tmp_path / "connection.json"
    monkeypatch.setattr(client, "CONFIG", path)
    client.save_private(path, json.dumps(config))
    calls = []

    def request(cfg, route, body=None):
        calls.append((route, body))
        return {"capabilities": ["desktop"]}

    monkeypatch.setattr(client, "request", request)
    client.report_inventory(config)
    assert ("/bridge/system-access", {"enabled": True}) in calls
    assert client.system_access_allowed(config)
    calls.clear()
    client.report_inventory(config)
    # Even a later server-side opt-out is never overwritten by an inventory poll.
    assert [route for route, _ in calls] == ["/bridge/inventory"]

    def offline(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(client, "request", offline)
    with pytest.raises(OSError):
        client.set_system_access(False)
    assert not client.system_access_allowed(config)
    calls.clear()
    monkeypatch.setattr(client, "request", request)
    client.report_inventory(config)
    assert not client.system_access_allowed(config)
    assert calls[-1][1]["status_access"] is False
    assert not any(route == "/bridge/system-access" for route, _ in calls)
    client.set_system_access(True)
    assert client.system_access_allowed(config)


def test_legacy_disabled_pairing_is_not_enabled_by_upgrade(tmp_path, monkeypatch):
    import json

    config = dict(server="https://server.example", device_id=str(uuid4()), token="test-device-key",
                  capabilities=["desktop", "system_read"])
    path = tmp_path / "connection.json"
    monkeypatch.setattr(client, "CONFIG", path)
    client.save_private(path, json.dumps(config))
    monkeypatch.setattr(client, "request", lambda *args, **kwargs: pytest.fail("Legacy opt-out was overridden"))
    client.initialize_system_access(config)
    assert client.read_config()["system_access"]["enabled"] is False
    assert not client.system_access_allowed(config)
    with pytest.raises(ValueError):
        client.initialize_system_access({**config, "device_id": str(uuid4())})


def test_service_checks_report_each_result_and_preserve_unknown(monkeypatch):
    from types import SimpleNamespace
    import copy

    calls, progress = [], []
    outputs = [
        "LoadState=loaded\nActiveState=active\nUnitFileState=enabled",
        "LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled",
    ]

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 3:
            raise client.subprocess.TimeoutExpired(command, 10)
        return SimpleNamespace(returncode=0, stdout=outputs[len(calls)-1])

    monkeypatch.setattr(client.subprocess, "run", run)
    result = client.check_services(lambda checks, current: progress.append((copy.deepcopy(checks), current)))
    assert [len(checks) for checks, _ in progress] == [0, 1, 2, 3]
    assert progress[-1][1] is None
    assert progress[-1][0]["lumen-watch.service"]["expected"] == "optional"
    assert progress[-1][0]["lumen-jobs.service"]["state"] == "unknown"
    assert result["services"]["lumen-server-connector.service"] == "active"
    assert all(command[:3] == ["systemctl", "--user", "show"] for command in calls)


def test_oneshot_idle_is_expected_but_failed_runs_still_fail(monkeypatch):
    outputs = iter([
        "LoadState=loaded\nActiveState=active\nUnitFileState=enabled\nType=simple\nResult=success",
        "LoadState=loaded\nActiveState=inactive\nUnitFileState=static\nType=oneshot\nResult=success",
        "LoadState=loaded\nActiveState=inactive\nUnitFileState=static\nType=oneshot\nResult=exit-code",
    ])
    monkeypatch.setattr(client.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=next(outputs)))
    checks = {}
    client.check_services(lambda values, current: checks.update(values))
    assert checks['lumen-watch.service'] == {'state':'inactive','load':'loaded','expected':'on-demand'}
    assert checks['lumen-jobs.service']['state'] == 'failed'
    assert checks['lumen-jobs.service']['expected'] == 'unknown'


def test_personal_memory_and_notes_have_separate_bounded_background_workers(monkeypatch,tmp_path):
    calls=[]
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path))
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'state'))
    (tmp_path/'state').mkdir();(tmp_path/'state/lumen.sqlite3').touch()
    (tmp_path/'lumen/files').mkdir(parents=True)
    for name in ('wissen_sync.py','memory_sync.py'):(tmp_path/'lumen/files'/name).touch()
    monkeypatch.setattr(client,'_NOTES_PROCESSES',{})
    monkeypatch.setattr(client.subprocess,'Popen',lambda args,**kwargs:calls.append(args) or SimpleNamespace(poll=lambda:None))
    for _ in range(2):
        client.sync_notes();client.sync_notes('memory_sync.py')
    assert [Path(args[1]).name for args in calls]==['wissen_sync.py','memory_sync.py']
    with pytest.raises(ValueError):client.sync_notes('../other.py')
