"""Offline synthetic model qualification; no private corpus, no network calls."""
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--scale', type=int, default=5000)
    args = parser.parse_args()
    if not 20 <= args.scale <= 5000:
        parser.error('Scale must be between 20 and 5000')
    os.environ['TOKENIZERS_PARALLELISM'] = 'false'
    os.environ['OPENBLAS_NUM_THREADS'] = '1'
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    from server.memory_embedding import Encoder, MODEL_VERSION
    from server.memory_core import Entry, search
    from check_memory_retrieval import evaluate
    import numpy as np
    fixture = json.loads((ROOT / 'tests/fixtures/memory/retrieval.json').read_text())
    entries = [Entry(**row) for row in fixture['entries']]
    start = perf_counter()
    encoder = Encoder(args.model)
    load_seconds = perf_counter() - start
    vectors = [list(encoder.encode(e.title + '\n' + e.text)) for e in entries]
    def find(query):
        needle = list(encoder.encode(query[:6000]))
        scores = {(e.id, e.revision): float(max(a @ b for a in v for b in needle))
                  for e, v in zip(entries, vectors)}
        return [e.id for e in search(entries, query, boundary='alice', limit=5, semantic=scores)]
    quality = evaluate(find, fixture['queries'])
    print(json.dumps({'quality': quality}), flush=True)
    start = perf_counter()
    matrix = np.stack([next(encoder.encode(f'Synthetic archive record {i}. Reference number {i}.'))
                       for i in range(args.scale)])
    indexing_seconds = perf_counter() - start
    times = []
    for case in fixture['queries']:
        start = perf_counter()
        needle = next(encoder.encode(case['query']))
        np.argsort(-(matrix @ needle))[:5]
        times.append((perf_counter() - start) * 1000)
    proc = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith(('VmRSS:', 'VmHWM:')))
    result = dict(model=MODEL_VERSION, quality=quality, scale_records=args.scale,
                  load_seconds=round(load_seconds, 3), indexing_seconds=round(indexing_seconds, 3),
                  vector_bytes=int(matrix.nbytes),
                  scale_warm_p95_ms=round(sorted(times)[int(len(times) * .95)], 2),
                  rss_mib=round(int(proc['VmRSS'].split()[0]) / 1024, 1),
                  peak_rss_mib=round(int(proc['VmHWM'].split()[0]) / 1024, 1),
                  limitations='Synthetic quality corpus is 20 records; scale corpus measures resource use only. Single-core cap is not a slow-CPU emulation.')
    Path(args.output).write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
