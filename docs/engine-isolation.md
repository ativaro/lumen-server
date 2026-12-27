# Engine contexts

Source state for OpenCode 2.6.7. The installed version has to be checked separately.

Since 2026-11-04, anonymous OpenCode inference and its automatic model selection are
disabled. Set-up access, OpenCode with your own key and explicitly
approved provider addresses are kept. This changes no stored
connection data. Engine, skill and plugin metadata need no AI connection;
The Rust tests in `rust/src/engine_process.rs` check the engine start with a
synthetic starter and are no proof of inference. Real model runs are checked by the release acceptance on
staging with the synthetic simulator account.

For a tool task, `rust/src/engine_process.rs` creates the profile
`LUMEN_DATA/engines/<account>/account/runtime/run-<task>` with mode 0700.
It is the engine's only write root. At start, `config/`,
`engine-plugins/` and `tmp/` are created anew. Setup probes get their own temporary profiles. The configuration allows only the
chosen connection. Lumen ships the entry point for LumenContinuity in the
profile. The start needs neither an SDK installation nor a package download.

The engine works with `OPENCODE_DB=:memory:`. To be able to continue,
the server saves the session encrypted in `sealed-<task>` next to the profile,
outside the engine's write root. The save confirmed with the task is
authoritative (`rust/src/taskexec_engine/checkpoint.rs`). If it is missing
on continuation or cannot be verified, the attempt ends.
A restart with an empty history could repeat a change.

The worker keeps waiting profiles and saves. `worker --once engines`
clears away leftovers of finished or removed tasks. `queued`, `running`,
`waiting_approval` and `pause_requested` are exempt.
The handling of interrupted tools is described in
[conversation history and execution receipts](agent-continuity.md).

A fresh, single-threaded
launcher activates Landlock and libseccomp before `exec`. No fallback execution
with broader rights. Requirement: x86_64/aarch64, Landlock ABI ≥ 6
(the interface is checked directly, not guessed from the kernel version number) and libseccomp.so.2. Older kernels can
use Vault, Files and deterministic reports; AI tasks report the missing
sandbox support. Docker settings stay without additional capabilities.

The program itself is the one in the image (`LUMEN_OPENCODE_BIN`, `/usr/local/bin/opencode`). The published
images come without it: there the API process loads the pinned release from its makers into
`LUMEN_DATA/code-runtime/engine/<version>/opencode`, beside the key file of the Code runtime
(`rust/src/engine_program.rs`); worker and Code runtime only read it. The sandbox allows reading and executing that
one file, not the folder around it, so the key stays out of reach.

Allowed for reading: system programs and libraries, CA certificates, DNS configuration,
its own process information and the public CPU/memory parameters it needs.
For writing: only its own engine profile. Symlink targets are subject to the
same limits. Other profiles, server files, PostgreSQL credentials and
other processes' environments stay unreadable. Metadata changes, ptrace, SysV IPC
and io_uring are blocked by seccomp. Signals stay within the engine process and its children. The standard and offline paths block Unix sockets and socket pairs completely through seccomp, including raised argument bits; no such descriptors are inherited at start. This way Unix file sockets stay unreachable on ABI 6–8 too. ABI ≥9 additionally mediates them in Landlock.

The explicit [native memory path](native-memory.md) already allows, from ABI ≥6 on,
only connected `AF_UNIX/SOCK_STREAM` pairs for OpenCode's internal
skill subprocesses, optionally with CLOEXEC/NONBLOCK. Normal Unix sockets and
datagram/SEQPACKET pairs stay blocked. This replaces the earlier broad
socket pair permission, which needed ABI ≥9. The state and peer checks
are documented in `tests/test_native_pipes.py`; the historical Talos acceptance
is under [server learning](memory/learning.md).

TCP: its own listen port; outgoing HTTPS port 443 and DNS 53, plus the one port of a provider address of your own approved by the server administration (`http://10.0.0.5:11434` → 11434; Landlock limits by port, not by address), unless the engine runs through the task's model relay. Other engine,
API and database ports are blocked. ABI ≥ 10 additionally limits UDP to DNS.
In the native memory path, additionally only the MCP port assigned to this run
is reachable; the service checks a short-lived access bound to the task.
This is not a domain allowlist: HTTPS targets stay reachable. Landlock does not hide
file metadata through `stat`; that gives no permission to read.
What OpenCode 2.6.7 turns on by itself stays off through the plugin list of both settings (normal runs and
Code): skills offered by connected MCP servers (`opencode.mcp.skill`), the tool that reaches into other sessions
(`opencode.tool.cross-session`) and the context caps for Claude and OpenAI models. The OpenAI plugin also limits
a ChatGPT sign-in; Lumen's server sends API keys only, so nothing is lost with it. A Code turn also has neither
the engine's shell nor its subagents: what they still do after the turn ends never reaches the conversation.

OpenCode's permissions start with `* = deny`. Normal tasks can use
Lumen domain tools through the server-side broker. In the native path, the specific Lumen skill and the task-bound
MCP catalogue are permitted. Arbitrary shell and file system tools stay blocked;
task, device and source rights are checked in the server. At most four processes
per API/worker process, in a worker with more than four task slots
(from its memory or `LUMEN_JOB_CONCURRENCY`) as many as there are slots, and in the task run
at most two per CPU start at the same time; at the next access, instances unused for ten minutes
are ended. Containers limit CPU, memory and PID count.

Start and confirmed process teardown wait outside the shared
administration lock. Starting processes and processes that have not yet ended still occupy
one of the four slots; the same process key starts at most once.
`engine_trace.timing_ms` contains content-free phase times of the answer path.

The starter is `lumen-backend isolate` (`rust/isolate`): Landlock, seccomp, resource limits and binding to the
starting process, after that it becomes the target program. `server/sandbox.py` follows the same rules, is no longer
shipped and only serves the tests as a comparison.

Check paths: `pytest tests/test_rust_isolate.py tests/test_sandbox.py tests/test_native_pipes.py` runs real
kernel negative tests in a child process, the same scenarios behind both starters; the Rust tests in
`rust/src/engine_process.rs` start the engine with its own profile and check cleanup and process end. No real
user context, no provider request. Live inference is checked separately.

Source: [Linux Landlock UAPI](https://docs.kernel.org/userspace-api/landlock.html).
libseccomp remains an unchanged system library under LGPL-2.1; its licence
and sources are provided by the Debian base system.

Historical VM evidence: a fresh Ubuntu 26.04 VM (kernel 7.0.0-34) reported ABI 8. This is not a renewed acceptance of the current account candidate. [libseccomp rule comparison](https://man7.org/linux/man-pages/man3/seccomp_rule_add.3.html).

## Showing capabilities

Under Settings → Capabilities and extensions there is a read-only overview
of MCP connections, additional plugins and skills. `GET /api/engine/extensions`
uses the existing account identity; private service connections keep their
device check. Endpoints, authentication headers, plugin options and complete
engine configurations are not published. The existing skills of the
native Lumen path come from its actual skill list. Skills that ship with OpenCode
but are not permitted there are explicitly marked as such.

The ordinary isolated setup runtime provides plugin and further
skill metadata without creating a model task or a delegated service connection.
“Configured” does not mean a live check or a blanket
permission for tools. On a read error, the plugin list stays unknown
instead of claiming a false empty list. The overview changes neither
configuration nor rights and offers no installation.
