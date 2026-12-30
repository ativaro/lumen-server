"""Large private trash, including the other 90,000 originals and their thumbnails."""

from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from database import connection
from photo_fixtures import private_owner
from test_auth import account
from test_photos import configure
from test_photo_trash import library, TRASH
from test_rust_api import auth, rust_server as rust_server


def test_ten_thousand_photos_one_confirmation(isolated_database, rust_server):
    owner, user = account()
    other, _ = account()
    folder = configure(owner, private_owner(user))
    target = dict(library=library(owner), all=True)
    headers = auth(owner)
    foreign = auth(other)
    with connection() as db:
        db.execute("""CREATE TEMP TABLE batch AS SELECT n, gen_random_uuid() id, gen_random_uuid() t,
                     gen_random_uuid() p, gen_random_uuid() person, gen_random_uuid() job FROM generate_series(1,100000) n""")
        db.execute(
            """INSERT INTO files(id,family,data_owner,author_id,folder_id,name,mime,size,sha256,trashed)
                      SELECT id,id,%s,%s,%s,n||'.jpg','image/jpeg',1,repeat('a',64),n<=10000 FROM batch""",
            (user['data_owner'], user['id'], folder),
        )
        db.execute(
            """INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,purpose,saved_from)
                      SELECT x,x,%s,%s,x||'.webp','image/webp',1,repeat('b',64),'photo_preview',id
                      FROM batch CROSS JOIN LATERAL unnest(ARRAY[t,p]) x""",
            (user['data_owner'], user['id']),
        )
        db.execute(
            """INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,processor_version)
                      SELECT id,%s,t,p,20,20,2 FROM batch""",
            (user['data_owner'],),
        )
        db.execute("INSERT INTO photo_people(id,data_owner) SELECT person,%s FROM batch", (user['data_owner'],))
        db.execute(
            """INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding)
                      SELECT gen_random_uuid(),%s,id,person,ARRAY[0,0,1,1],array_fill(0::real,ARRAY[128]) FROM batch""",
            (user['data_owner'],),
        )
        db.execute(
            """INSERT INTO photo_analysis(file_id,data_owner,model,categories)
                      SELECT id,%s,'test','[]' FROM batch""",
            (user['data_owner'],),
        )
        album = db.execute(
            "INSERT INTO photo_albums(id,data_owner,title) VALUES(gen_random_uuid(),%s,'Trip') RETURNING id",
            (user['data_owner'],),
        ).fetchone()['id']
        db.execute(
            "INSERT INTO photo_album_items(album_id,family,source_id,data_owner) SELECT %s,id,id,%s FROM batch",
            (album, user['data_owner']),
        )
        db.execute(
            """INSERT INTO tasks(id,actor_id,data_owner,title,prompt,kind,state,media_file,idempotency_key,request_hash,conversation_id)
                      SELECT job,%s,%s,'Read','Read','photo_process','completed',id,id::text,'test',job FROM batch""",
            (user['id'], user['data_owner']),
        )
        for table in ('files', 'photos', 'tasks', 'photo_people', 'photo_faces', 'photo_analysis', 'photo_album_items'):
            db.execute('ANALYZE ' + table)
    start = monotonic()
    view = rust_server.post(TRASH, headers=headers, json=target, timeout=180)
    assert view.status_code == 200, view.text[:200]
    token = view.json()
    assert len(token['files']) == 10000
    print('preview seconds', monotonic() - start)

    def timed(method, path, headers, **kwargs):
        begin = monotonic()
        result = rust_server.request(method, path, headers=headers, timeout=180, **kwargs)
        return result.status_code, round(monotonic() - begin, 3), result.text[:160]

    with ThreadPoolExecutor(max_workers=5) as pool:
        pending = pool.submit(timed, 'POST', TRASH, headers, json=dict(target, confirmation=token['confirmation']))
        with connection() as db:
            while (
                not pending.done()
                and not db.execute("""SELECT 1 FROM pg_locks
                    WHERE locktype='advisory' AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                    AND granted""").fetchone()
            ):
                sleep(0.01)
        checks = [pool.submit(timed, 'GET', '/api/photos?trash=true&limit=2', who) for who in (headers, foreign)]
        writes = [
            pool.submit(timed, 'POST', '/api/file-folders', who, json={'name': 'Other work'})
            for who in (headers, foreign)
        ]
        result = pending.result()
        reads = [r.result()[:2] for r in checks]
        changes = [r.result()[:2] for r in writes]
        print('confirm, reads (same/other), writes (same/other)', result, reads, changes)
        assert result[0] == 200, result
        assert [r[0] for r in reads] == [200, 200] and changes[1][0] == 200
    with connection() as db:
        for table, expected in [
            ('files', 270000),
            ('photos', 90000),
            ('tasks', 100000),
            ('photo_faces', 90000),
            ('photo_analysis', 90000),
            ('photo_people', 90000),
            ('photo_album_items', 90000),
            ('storage_gc', 30000),
        ]:
            assert db.execute('SELECT count(*) n FROM ' + table).fetchone()['n'] == expected, table
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.purged'").fetchone()['n'] == 30000
