# Confirmed handoff

In the personal account, self-contained conversation tasks can be handed over to another place of execution after completion,
interruption or confirmed stopping.
The web view shows the target device, the explicitly confirmed interim state and the
previous result files. A new follow-up task still has its own ID.

Every handoff raises the durable generation. Claim, lease and completion are bound
to generation and revision. A double takeover starts no second
executor; a late worker cannot overwrite a newer state. After four
handoffs a new task is required. Routines and technical reports
are not reinterpreted as a free desktop task.

The desktop polls outward only. Before local execution a native confirmation
appears; only the task, interim state and explicitly attached
context go to its existing engine. Implicit desktop memory, local
files and tools are disabled. A private receipt is written before the
start. The desktop renews a 60-second lease and stops at the latest after
40 seconds without confirmation. Unclear crashes are not automatically executed
again. A lost result upload stays recognisable as an interruption.

Text execution is the qualified scope. General desktop write actions,
browser control or transferring internal LLM sessions are not part
of this handoff path. Other released diagnostic and management actions have
their own [device contract](device-management.md).

Check: `pytest tests/test_handoffs.py`, native Qt test
`files/test_server_handoff.py`; web target and interim state and 390/768/1440px in the browser.
The negative tests use synthetic model answers. In addition,
`tests/test_engine_live.py` passes with real local inference on server and desktop,
native Qt confirmation, separate results and an actual
API process restart before the memory sync (see `verification.md`).

The current pairing is managed in the server and synchronisation settings of the
desktop. The earlier native view with three tabs for tasks,
backup status and memory revision is a historical way of operating; it is
not a precondition for today's shared server apps.
The receipt is sent after the local SQLite commit, not already on fetching.
An outdated state after a change of content or rights is rejected.
The server shows time and number of the confirmed syncs in the device view.
