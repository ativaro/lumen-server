"""Synthetic 5k-index probe inside a disposable, resource-capped app container.

Run with: docker exec -i lumen-memory-budget-worker-1 python - < scripts/check_memory_budget.py
No personal stores or provider configuration are read. Needs the installed optional search model.
"""
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from server.memory_core import Entry
from server.memory_local import retrieve


def main():
    events = Path('/sys/fs/cgroup/memory.events')
    before = dict(line.split() for line in events.read_text().splitlines())
    cache = Path(tempfile.mkdtemp(prefix='memory-budget-', dir='/data'))
    entries = [Entry('preference', 'Antwortstil', 'Ich bevorzuge kurze Antworten.', '1', 'synthetic', allowed=True)]
    entries.extend(Entry(str(i), 'Archive', 'Synthetic archived record '+str(i), '1', 'synthetic', allowed=True)
                   for i in range(4999))
    started = time.monotonic()
    for attempt in range(12):
        result = retrieve(entries, 'I like concise answers.', boundary='synthetic',
                          home='/data/memory-search', cache=cache)
        with sqlite3.connect(next(cache.glob('*.sqlite3')).as_uri()+'?mode=ro', uri=True, timeout=5) as db:
            ready, total = db.execute('SELECT coalesce(sum(complete),0),count(*) FROM records').fetchone()
        print(json.dumps(dict(attempt=attempt, seconds=round(time.monotonic()-started, 2),
                              mode=result['mode'], reason=result.get('reason'), ready=ready, total=total)), flush=True)
        if ready == total == 5000 and result['mode'] == 'hybrid':
            assert ('preference', '1') in result['scores']
            after = dict(line.split() for line in events.read_text().splitlines())
            assert after['oom_kill'] == before['oom_kill'], 'Model process exceeded the container budget'
            print('PASS: 5000 records, cross-language retrieval, no OOM during probe; '+str(cache))
            return
        time.sleep(22)
    raise AssertionError('Index did not converge within bounded retries; diagnostic cache: '+str(cache))


if __name__ == '__main__':
    main()
