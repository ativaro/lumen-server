"""Synthetic retrieval evaluation; no user files, provider calls or runtime writes."""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def evaluate(retrieve, cases):
    outcomes = {}
    times = []
    for case in cases:
        start = perf_counter()
        found = retrieve(case['query'])
        times.append((perf_counter() - start) * 1000)
        valid = bool(set(found) & set(case['expected'])) if case['expected'] else not found
        outcomes.setdefault(case['category'], []).append(valid)
    return {'cases': len(cases), 'by_category': {
        key: {'passed': sum(values), 'total': len(values), 'rate': round(sum(values)/len(values), 3)}
        for key, values in outcomes.items()}, 'p95_ms': round(sorted(times)[int(len(times)*.95)], 2)}


def main():
    from server.memory_core import Entry, search
    parser = argparse.ArgumentParser()
    parser.add_argument('--desktop-files', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.desktop_files.resolve()))
    from wissen_data import search as old_search
    fixture = json.loads((ROOT/'tests/fixtures/memory/retrieval.json').read_text())
    entries = [Entry(**row) for row in fixture['entries']]
    old = [dict(row, source='synthetic') for row in fixture['entries']]
    result = {
        'desktop_text_baseline': evaluate(lambda q: [r['id'] for r in old_search(old,q,5)],fixture['queries']),
        'server_text_baseline': evaluate(lambda q: [r['id'] for r in sorted(old,key=lambda r:-r['updated'])
            if q.casefold() in r['title'].casefold() or q.casefold() in r['text'].casefold()][:5],fixture['queries']),
        'shared_text': evaluate(lambda q: [r.id for r in search(entries,q,boundary='alice',limit=5)],fixture['queries'])}
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
