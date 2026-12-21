# Gemeinsame Text- und Bedeutungssuche

Die unterstützten Serverimages enthalten das gepinnte mehrsprachige Suchmodell
und die gepinnte ONNX-Runtime-Bibliothek. Der native Worker (`rust/src/worker/encoder.rs`)
lädt es nach dem Start einmal in seinem Speicherbudget; API und Werkzeugprozesse verwenden
denselben privaten Unix-Socket. Eine Python-Suchumgebung gibt es nicht mehr. Es wird nicht für jede Antwort neu geladen. Rund 500 MiB RAM sind
geteilte Serverkapazität, nicht pro Konto zu rechnen.

Bestätigte Gedächtnis-Einträge und für KI freigegebene Notizen werden vor dem Ranking
nach aktuellen Konto-, Ressourcen- und Empfängerrechten gefiltert. Indizes bleiben
pro Konto und Inhaltsart getrennt. Das Suchmodell ersetzt weder das generative
Antwortmodell noch Einwilligungen. Bei fehlendem oder ausgelastetem Dienst bleibt
Textsuche verfügbar. Status und Installationsgrenzen: [Einrichtung](installation.md).
Der gekoppelte Desktop verwendet denselben aktuellen Serverbestand und dessen
Suchdienst. Ohne Kopplung verwendet er die gemeinsam gehaltenen Suchmodule mit
seinem lokalen Prozess. Bestehende lokale Inhalte werden dabei nicht übertragen.
Vertrag und Grenzen: [Gemeinsamer Gesprächskontext](sync.md).

## Historische Vergleichsmessung und erste Integration (08.10.2026)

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
The selected export targets x86 AVX2; other CPU architectures remain unqualified.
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
