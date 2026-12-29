# Shared text and meaning search

The supported server images contain the pinned multilingual search model
and the pinned ONNX Runtime library. The native worker (`rust/src/worker/encoder.rs`)
loads it once after start within its memory budget; API and tool processes use
the same private Unix socket. There is no Python search environment any more. It is not reloaded for every answer. About 500 MiB of RAM are
shared server capacity, not to be counted per account.

Confirmed memories and notes released for AI are filtered before ranking
by the current rights of account, resource and recipient. Indexes stay
separate per account and content type. The search model replaces neither the generative
answer model nor consents. When the service is missing or busy,
text search stays available. Status and installation limits: [Setup](installation.md).
The paired desktop uses the same current server data and its
search service. Without pairing it uses the jointly maintained search modules with
its local process. Existing local content is not transferred in the process.
Contract and limits: [Shared conversation context](sync.md).

## Historical comparison measurement and first integration (2026-10-08)

Baseline: 125 synthetic queries against 20 explicitly authored records. This is a
small development corpus, not a production-quality or all-languages certification.
Contains exact phrases, paraphrases, cross-language queries and absent identifiers.
The server baseline reproduces its ILIKE substring retrieval; the desktop baseline
calls the existing notebook search. Separate boundary tests cover denied entries.

The comparison script and the server's Python search contract were removed with the
Python backend (R26); the ranking now lives in the crate shared with the desktop
(`rust/shared/memory`, R11), which replaces the desktop's `files/memory_core.py` once its service
uses it. Current text-only results do not meet the semantic
quality target. In particular cross-language retrieval needs the embedding step.
No active runtime or storage migration is performed by the evaluation script.

## Local semantic candidate (08 October 2026)

The pinned quantized multilingual MiniLM model was evaluated with a Python script that
is retired together with the Python encoder; the native encoder (`rust/src/memory_encoder.rs`)
produces the same vectors bit for bit (`rust/tests/fixtures/memory_encoder.json`). No automatic download or activation occurs.
The encoder verifies SHA-256, runs on one CPU thread and covers long notes through
overlapping 126-token fragments; queries and index vectors stay local.

The upstream [model card](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)
declares Apache-2.0, 384 dimensions and a 128-token model context. Pinned revision:
`e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, file `onnx/model_quint8_avx2.onnx`.
The selected export is quantized for AVX2 and runs on every x86_64 processor with SSE4.2 as well. Its vectors differ
slightly between processors (lowest cosine of 134 windows against the same window on the reference machine: 0.997 with
AVX2, 0.989 with SSE4.2 only); `retrieval_with_the_model_meets_its_floors` (`rust/src/worker/encoder.rs`) passes with
the same Recall@5 on all three, measured on 29.12.2026 with emulated processors. That test computes index and questions
on one processor. After a move to another one the stored vectors stay (same model version) while questions and new
entries are computed there; this mixed case is not measured. Other CPU architectures remain unqualified.
Model plus tokenizer download: 127,535,388 bytes; runtime packages are additional.

Measured with ONNX Runtime 1.30.0, tokenizers 0.23.2 and NumPy 2.5.3, systemd
MemoryMax=2G, CPUQuota=100% and affinity to one logical CPU:

- Hybrid: exact 40/40, paraphrases 18/20, cross-language 54/60, absent 5/5.
- 112/120 positive cases (93.3%); desktop paraphrase baseline was 8/20.
- 5,000 synthetic short records: 500.3 MiB process RSS, 7.68 MB vectors,
  11.57 seconds encoding, 0.342 seconds model load, warm vector query p95 2.3 ms.
- These timings exclude application/database/UI/provider overhead; the scale
  corpus measures resources, not search quality. A one-core cap is not a slow VM.
  Full Desktop/Server coexistence under 2 GiB remains unverified.

The user accepted this memory cost; the planning budget is now 600 MiB additional
resident search memory. The activation UI must disclose roughly **500 MiB RAM**
while in use, **128 MB model download**, additional runtime packages, and actual
text/indexing/hybrid status before enabling the feature. Server model memory is
shared capacity, not a promise of one separate model per account.

The rebuildable SQLite index commits bounded fragments, resumes after interruption,
checks model/content/revision and drops revoked entries. It stores vectors without
source text. Index scores cannot grant access: the common ranker independently
filters visibility and rejects stale revisions. The native worker holds one
model per installation, with a three-second foreground timeout and bounded
background indexing. Busy/missing/failed models explicitly fall back to text search.
Desktop forget/privacy changes and server document/membership revocations clear
cached vectors; foreground authorization snapshots cannot refill a revoked cache.
The worker returns matching text fragments, not just the beginning of long records.

Code integration is verified with synthetic profiles and a disposable PostgreSQL
database: real multilingual recall, correction, forgetting, background resume and
busy-model fallback. The Desktop source publishes `memoryContextChanged(dict)`
version 1; fields are message/session ID, phase, source ID/revision/path/title/origin/
source_kind, and retrieval state. `prepared` means selected; `submitted` follows
engine request acknowledgement. Neither phase claims the model actually relied on
every source. No note bodies or learning candidates are included in this UI signal.

The visible resource hint was checked in a synthetic Desktop window before/after
activation, and the web component at 320/768/1024/1440 pixels with mocked status
responses (German and English). Actual API authorization/status was tested separately.
These are source/test-profile checks: installed deployment, model installer, full
LLM/settings/sync parity, and full-runtime 2-GiB coexistence remain pending.
