"""What the real engine (`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`) gets to do in a Code turn,
against the provider stand-in of tests/test_provider_wait.py."""
import json
import os
import re
from pathlib import Path

import pytest

from test_code_external_execution import ssh_target  # noqa: F401
from test_provider_wait import (ENGINE, chat, coding, lumen_call, project_runtime, row,  # noqa: F401
                                stand_in, work)
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")


def answered(coding, prompt=None):
    identity = coding.turn(prompt) if prompt else coding.turn()
    work()
    task = row(identity)
    assert task["state"] == "completed", (task["error"], coding.stand_in.seen, task["engine_trace"])


def results(value):
    """The tool results of the turn this request belongs to."""
    asked = max(i for i, message in enumerate(value["messages"]) if message["role"] == "user")
    return [str(message["content"]) for message in value["messages"][asked:] if message["role"] == "tool"]


def test_on_an_ssh_machine_commands_go_through_lumen_and_outlast_the_turn(ssh_target, coding):  # noqa: F811
    """The engine's own shell hands a long command to the background and ends the turn without it, and its
    subagents work on behind a finished turn: a Code turn has neither."""
    stand_in = coding.stand_in
    # The machine is this person's; the runtime reads the file at every request.
    targets = Path(os.environ["LUMEN_CODE_SSH_TARGETS"])
    record = json.loads(targets.read_text())
    record["builder"]["owners"] = [str(coding.user["id"])]
    targets.write_text(json.dumps(record))
    selected = coding.client.post(coding.base + "/execution", json={"target": "builder"})
    assert selected.status_code == 200 and selected.json()["target"] == "builder", selected.text

    def script(value):
        if results(value):
            return None
        before = [str(m["content"]) for m in value["messages"] if m["role"] == "tool"]
        if not before:
            return lumen_call(value, "lumen_computer_run",
                              {"command": "sleep 4; echo finished on the machine | tee marker", "wait": 1})
        job = re.search(r'"id":\s*"([^"]+)"', before[0])
        assert job, before
        return lumen_call(value, "lumen_computer_status", {"id": job[1], "wait": 30})

    stand_in.script = script
    answered(coding)
    first = results(stand_in.runs()[-1])
    assert re.search(r'"running":\s*true', first[0]), first
    offered = {tool["function"]["name"] for value in stand_in.runs() for tool in value["tools"]}
    assert "read" in offered and not offered & {"bash", "shell", "subagent", "task"}, offered
    # What replaces the subagents of a Build turn.
    assert "lumen_subtask" in json.dumps(stand_in.runs()[-1]["tools"])

    answered(coding, "Wie weit ist der Befehl?")
    seen = results(stand_in.runs()[-1])
    assert "finished on the machine" in seen[0] and re.search(r'"exit_code":\s*0', seen[0]), seen
    # It ran on the machine, and what it wrote came back to the project.
    remote = ssh_target.root.parents[1] / "remote"
    assert [path.read_text() for path in remote.glob("lumen-project-*/working/marker")] == ["finished on the machine\n"]
    assert (coding.folder / "marker").read_text() == "finished on the machine\n"
