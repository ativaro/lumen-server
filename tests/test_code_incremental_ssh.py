import io
import json
from server.code_runner import Projects
from server.code_workload_client import Process, request
from test_code_external_execution import ssh_target


def test_identical_sources_and_dependencies_are_not_transferred_twice(ssh_target):
    projects=Projects(ssh_target.root.parents[1])
    (ssh_target.root/'.ready').write_text('fixture')
    (ssh_target.working/'large.bin').write_bytes(b'12345678'*(256*1024))
    (ssh_target.working/'package-lock.json').write_text('{"version":1}')
    (ssh_target.working/'remove.txt').write_text('delete later')
    def run(command):
        identity=projects.run(ssh_target,command)
        box=projects.job(ssh_target,identity)['process'].box
        assert Process(box,identity,io.BytesIO()).wait(timeout=20)==0
        return request(box,'GET','/jobs/'+identity)['evidence']
    try:
        first=run('mkdir -p node_modules/test; head -c 1048576 /dev/zero > node_modules/test/data')
        second=run('test -s node_modules/test/data; test -s large.bin')
        assert first['uploaded_bytes']>2*1024*1024
        assert first['downloaded_bytes']>1024*1024
        assert second['cache_reused']
        assert second['uploaded_bytes']<20000 and second['downloaded_bytes']<20000
        (ssh_target.working/'package-lock.json').write_text('{"version":2}')
        (ssh_target.working/'remove.txt').unlink()
        (ssh_target.working/'new.bin').write_bytes(b'\0changed binary')
        third=run('test ! -f remove.txt; grep -q "2" package-lock.json; test -s new.bin; test -s node_modules/test/data')
        assert third['uploaded_bytes']<30000
        assert third['input']!=second['input']
        print(json.dumps({'first':first['uploaded_bytes'],'repeat':second['uploaded_bytes'],'changed':third['uploaded_bytes'],'dependency_repeat':second['downloaded_bytes']}))
    finally:
        for box in projects.boxes.values():box['service'].terminate()
