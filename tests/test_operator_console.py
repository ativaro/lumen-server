import importlib.util
import json
from pathlib import Path
import threading
import urllib.error
import urllib.request
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "lumen_operator", Path(__file__).resolve().parents[1] / "deploy/operator_console.py"
)
operator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(operator)


def test_host_console_requires_token_origin_and_fixed_operation(tmp_path):
    console = operator.Console()
    thread = threading.Thread(target=console.serve_forever, daemon=True)
    thread.start()

    def call(body=None, **headers):
        request = urllib.request.Request(
            console.origin + ("/run" if body else "/status"),
            data=json.dumps(body).encode() if body else None,
            headers={"Content-Type": "application/json", **headers},
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    try:
        assert call()[0] == 403
        headers = {"Authorization": "Bearer " + console.token, "Origin": console.origin}
        assert call(**headers)[1]["state"] == "idle"
        assert (
            call(
                {"action": "recover"}, Authorization=headers["Authorization"], Origin="https://other.invalid"
            )[0]
            == 403
        )
        assert call({"action": "shell", "command": "bad"}, **headers)[0] == 400
        console.guard.acquire()
        assert call({"action": "recover"}, **headers)[0] == 409
        console.guard.release()
        seen = []

        def run(args, **kw):
            key = Path(args[args.index("--password-file") + 1])
            assert key.read_text() == "synthetic-recovery-password"
            assert key.stat().st_mode & 0o077 == 0
            assert "synthetic-recovery-password" not in args
            seen.append(key)
            return type("Result", (), {"returncode": 0})()

        body = dict(
            action="backup", repository=str(tmp_path / "repo"), password="synthetic-recovery-password"
        )
        with patch.object(operator.subprocess, "run", side_effect=run):
            assert call(body, **headers)[0] == 202
            assert console.guard.acquire(timeout=5)
            console.guard.release()
        assert console.job["state"] == "done"
        assert len(seen) == 1 and not seen[0].exists()
    finally:
        console.shutdown()
        console.server_close()
        thread.join()


def test_operator_commands_use_fixed_helpers_and_separate_destination(tmp_path):
    import pytest

    values = dict(
        repository=str(tmp_path),
        password="test",
        action="restore",
        destination=str(tmp_path / "new"),
        project="lumen-new",
    )
    result = operator.command(values)
    assert result[1].endswith("/deploy/recovery.py") and "restore" in result
    with pytest.raises(ValueError):
        operator.command({**values, "destination": str(operator.ROOT)})
    with pytest.raises(ValueError):
        operator.command({**values, "project": "$(bad)"})
    with pytest.raises(ValueError):
        operator.command({**values, "action": "update", "sha256": "bad"})
