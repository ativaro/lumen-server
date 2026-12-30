"""Scale probe for a fresh, disposable photo library. No default connection or live endpoint.

Use 'python3 tests/photo_search_scale.py bilder.vec.tsv' to pipe the deterministic
772-byte records into seed(db, user, folder, stream). Run exercise with that test
account's HTTP client and a callback executing lumen-backend tool in the worker.
The ten concurrent requests have different texts to avoid the text cache.
"""
import concurrent.futures
import json
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4

MODEL = "siglip2-b16-224-v1-mu1"
COUNT = 100_000
TEN = "Zwei Kinder mit einem bunten Drachen auf einer grünen Wiese"


def vectors(path, count=COUNT):
    import numpy as np

    samples = np.array([line.split('\t')[1].split() for line in Path(path).read_text().splitlines()], dtype='f4')
    assert samples.shape == (120, 768)
    samples /= np.linalg.norm(samples, axis=1, keepdims=True)
    mean = np.fromfile(Path(__file__).resolve().parents[1] / 'rust/src/photo_vector_mean.bin', dtype='<f4')
    rng = np.random.default_rng(1)
    for start in range(0, count, 1024):
        n = min(count - start, 1024)
        i, j = rng.integers(0, 120, (2, n))
        a = rng.uniform(.6, 1., (n, 1)).astype('f4')
        noise = rng.standard_normal((n, 768)).astype('f4')
        mixture = a*samples[i] + (1-a)*samples[j] + .45*noise/np.linalg.norm(noise, axis=1, keepdims=True)
        residual = mixture/np.linalg.norm(mixture, axis=1, keepdims=True) - mean
        peak = np.max(abs(residual), axis=1, keepdims=True).astype('<f4')
        values = np.rint(residual/peak*127).astype('i1')
        yield np.hstack((values, peak.view('i1'))).tobytes()


def seed(db, user, folder, stream, count=COUNT):
    """The caller creates one empty library and one synthetic user in the disposable database."""
    assert db.execute("SELECT NOT EXISTS(SELECT FROM files) AND count(*)=1 FROM users WHERE id=%s AND email='probe@test.invalid'", (user,)).fetchone()[0]
    with db.transaction():
        db.execute("""CREATE TEMP TABLE sample(n int PRIMARY KEY, id uuid DEFAULT gen_random_uuid(),
                    family uuid DEFAULT gen_random_uuid(), v bytea) ON COMMIT DROP""")
        with db.cursor().copy("COPY sample(n,v) FROM STDIN") as copy:
            for i in range(count):
                data = stream.read(772)
                assert len(data) == 772
                copy.write_row((i, data))
        db.execute("""CREATE TEMP TABLE names ON COMMIT DROP AS SELECT n,gen_random_uuid() person,
                   gen_random_uuid() album,ROW(%s::uuid,NULL)::lumen_data_owner owner FROM generate_series(0,199) n""", (user,))
        db.execute("INSERT INTO photo_people(id,data_owner,name) SELECT person,owner,'Person '||n FROM names")
        db.execute("INSERT INTO photo_albums(id,data_owner,title) SELECT album,owner,'Ferien '||n FROM names")
        db.execute("""INSERT INTO files(id,family,data_owner,folder_id,author_id,name,mime,size,sha256,taken)
                      SELECT s.id,s.family,a.owner,%s,%s,'Foto-'||s.n||'.jpg','image/jpeg',1,repeat(replace(s.id::text,'-',''),2),
                             timestamp '2026-12-01' - s.n*interval '23 minutes'
                      FROM sample s JOIN names a ON s.n%%200=a.n""", (folder, user))
        db.execute("""INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,processor_version,metadata)
                      SELECT s.id,a.owner,s.id,s.id,800,600,2,
                             jsonb_build_object('latitude',47.01+(a.n/20)*0.1,'longitude',7.01+(a.n%20)*0.1,
                                                'comparison_version',1,'comparison_hash',repeat('0',128))
                      FROM sample s JOIN names a ON s.n%200=a.n""")
        db.execute("""INSERT INTO photo_analysis(file_id,data_owner,model,categories,vector,vector_model,words)
                      SELECT s.id,a.owner,'fixture','[]',s.v,%s,'Rechnung Nummer '||s.n||
                             CASE WHEN s.n%%1000=0 THEN ' Quittung' ELSE '' END
                      FROM sample s JOIN names a ON s.n%%200=a.n""", (MODEL,))
        db.execute("""INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding)
                      SELECT gen_random_uuid(),a.owner,s.id,a.person,ARRAY[.1,.1,.2,.2],array_fill(0::real,ARRAY[128])
                      FROM sample s JOIN names a ON s.n%200=a.n""")
        db.execute("""INSERT INTO photo_album_items(album_id,data_owner,family,source_id)
                      SELECT a.album,a.owner,s.family,s.id FROM sample s JOIN names a ON s.n%200=a.n""")
    for table in ['files', 'photos', 'photo_faces', 'photo_album_items', 'photo_analysis', 'photo_people', 'photo_albums']:
        db.execute("ANALYZE " + table)
    assert db.execute("SELECT count(*) FROM photo_analysis WHERE octet_length(vector)=772 AND words IS NOT NULL").fetchone()[0] == count


def invocation(db, user):
    """A running task and the same receipt consumed by the native dispatcher."""
    task, call = uuid4(), uuid4()
    db.execute("""INSERT INTO tasks(id,data_owner,actor_id,conversation_id,title,prompt,idempotency_key,
                  request_hash,state,generation,lease_until) VALUES(%s,ROW(%s,NULL)::lumen_data_owner,
                  %s,%s,'Synthetic','Synthetic',%s,'synthetic','running',1,now()+interval '5 minutes')""",
               (task, user, user, task, str(task)))
    db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments)
                  SELECT %s,id,data_owner,actor_id,'lumen_files_search',%s::jsonb FROM tasks WHERE id=%s""",
               (call, json.dumps({'kind':'images', 'query':'Sonnenuntergang am See'}), task))
    return json.dumps(dict(task=str(task), call=str(call), generation=1)).encode()


def exercise(client, tool, report, count=COUNT):
    """Report even failed requests. Do not silently omit a timeout from the result."""
    def page(q, after=None, barrier=None):
        params = dict(q=q, limit=60, sense=True)
        if after:
            params['after'] = after
        if barrier:
            barrier.wait(10)
        start = time.monotonic()
        try:
            result = client.get('/api/photos', params=params)
            elapsed = time.monotonic()-start
            if result.status_code != 200:
                return elapsed, {}, 'HTTP ' + str(result.status_code)
            data = result.json()
            if q == 'Quittung':
                ok = len(data['items']) == min(60, (count+999)//1000) and all(r['match']=='words' for r in data['items'])
            else:
                s = data['sense']
                ok = s['searched'] == s['of'] == s['read'] == count and s['state']=='ready' and len(data['items']) == 60
            return elapsed, data, 'ok' if ok else str(data.get('sense', 'incomplete'))
        except Exception as error:
            return time.monotonic()-start, {}, type(error).__name__

    def one(name, q, target, after=None):
        elapsed, data, state = page(q, after)
        report(name, elapsed, target, state)
        return data

    assert len(TEN.split()) == 10
    one('literal', 'Quittung', .25)
    one('cold', 'Hund am Strand', 3.)
    first = one('warm', 'Katze im Schnee', .5)
    if first.get('next_cursor'):
        second = one('next', 'Katze im Schnee', .5, first['next_cursor'])
        assert not {r['id'] for r in first['items']} & {r['id'] for r in second.get('items', [])}
    else:
        report('next', 0, .5, 'no cursor')
    one('ten words', TEN, .5)
    elapsed, result = tool()
    rows = result.get('result', [])
    ok = len(rows)==50 and rows[0]['total']==0 and rows[0]['sense']['searched']==count
    report('tool', elapsed, .5, 'ok' if ok else str(result.get('status','incomplete')))
    barrier = threading.Barrier(10)
    with concurrent.futures.ThreadPoolExecutor(10) as pool:
        trials = list(pool.map(lambda i: page(f'Berglandschaft mit Wolken {i}', barrier=barrier), range(10)))
    report('parallel', max(t for t,_,_ in trials), 3., 'ok' if all(s=='ok' for _,_,s in trials) else 'failed')
    print('parallel individual', [(round(t,4),s) for t,_,s in trials])


if __name__ == '__main__':
    for block in vectors(sys.argv[1], int(sys.argv[2]) if len(sys.argv)>2 else COUNT):
        sys.stdout.buffer.write(block)
