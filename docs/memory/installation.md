# Local semantic search

Desktop: Lumen Knowledge → About you → Set up semantic search, then choose
“Set up semantic search · about 128 MB model” in the existing
setup wizard.
Server: the server image contains the model and a separate runtime under `/opt/lumen-memory`
and so turns semantic search on for all accounts. The server downloads nothing
afterwards and has no setup of its own; the status appears with the memory.
`LUMEN_MEMORY_HOME` points to a different package (tests, own builds). If the
model is missing, text search remains. An environment that administrators set up earlier
under `<data directory>/memory-search/model` is no longer read.
This does not activate any memory or learning permissions or synchronization.
The wizard also shows solutions/automatic adoption and the resource notice.

First qualified platform: Linux x86_64 with SSE4.2, like the
pinned server image that is shipped (server without a Python search environment, as of 2026-11-13). Other platforms keep text search.
Server: about 500 MiB of memory permanently for one shared model.
Desktop: additionally during a local search; 128 MB of model files,
runtime packages and up to 256 MiB of index. Setup requires 1 GiB of free
space. The fresh test download used 317 MiB including Python packages.

Server installer `rust/src/memory_install.rs` (image build
`lumen-backend memory-install DIR`): fixed model revision, the ONNX Runtime library
from the pinned onnxruntime-1.30.0 wheel, everything checked with SHA-256 and published
atomically only after the check passed; no virtual environment, no Python packages.
No search downloads anything from the network automatically. Model card, license and the original notices
of the library are installed with it. The desktop uses its own installer.
A failed download aborts the image build and publishes no
incomplete environment.

Desktop uses the existing cancellable setup process; the server brings the model
in the image. On the server, the native worker loads the model once at start
in its own process and memory budget. Nothing is precomputed on the first
start: each search of an account covers up to 32 fragments
(`LUMEN_MEMORY_BATCH`), and a background step continues until up to 20 s after the last
search. Until an entry has been covered, word search counts for it. The index is
additionally under `memory-index/accounts/<account>`; stored entries stay unchanged.
API and tool processes use its private Unix socket; account indexes and note/memory indexes stay separate.
On the desktop, the separate local search process still applies. If the
service is missing, overloaded or down, text search stays available.
An available model activates neither learning nor new content permissions.

## Historical installation acceptance of 2026-10-08

Checks: fresh native installation with real downloads, checksums and
multilingual retrieval; server setup with real HTTP/PostgreSQL rights; errors and abort
before activation; wizard settings; web component with keyboard and 320–1440 px.
The browser component test simulates the setup response; the real installation
was carried out separately through the authenticated HTTP endpoint.
Since the controlled installation on 2026-10-08, the personal intermediate state
is also active in the local user installation: desktop files from `9d2b246`,
server API/worker `lumen-server-memory:d894dd5`, web
`lumen-server-web-memory:d894dd5`. Both search environments are installed and checked with
synthetic German and English search. Existing permissions unchanged;
personal sync and server learning stay opt-in. Open desktop windows keep
their loaded state until they are next opened. Project sync and complete
retrieval parity are not released yet. No Forgejo update in this step.

## Resource acceptance 2026-10-08

Separate Compose test stack with real API, worker, PostgreSQL, Caddy and
Restic services, together 1 CPU of quota and 1,872 MiB of hard container limits,
swap switched off. API/worker 736 MiB and 0.35 CPU each; DB 224 MiB/0.20 CPU;
web 128 MiB/0.05 CPU; Restic 48 MiB/0.05 CPU. No production data used.
This limits the app services; it is not a complete VM with the guest kernel measured too.

Fresh model installed through the authenticated setup endpoint (22.65 s).
Then real German and English retrieval in API and worker (~2.1 s).
5,000 synthetic short entries were fully built with limited background runs in
78.44 s; the temporary text fallback stayed visible. Search processes
at most about 506.2 MiB RSS, the whole worker container at most 548.13 MiB; no OOM,
no limit event and no restart. Further container peaks: API 108.38 MiB,
DB 146.67 MiB, web 31.41 MiB, Restic 15.87 MiB (not necessarily at the same time).

The first run found a model lock released too early during process shutdown.
A deterministic process test reproduces this overlap; the lock now stays
until the process ends. The values above come from the corrected
version. The Python check script of the time was dropped with the Python encoder; the values
in this section apply to the Python state of 2026-10-08.

Not claimed: simultaneous image processing, local generative inference or
any number of active users on 2 GiB. The generative learning and tool test was
carried out separately against the configured cloud provider. The optional search
needs no GPU and no local generative model.
