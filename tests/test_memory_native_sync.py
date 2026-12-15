"""Two actual desktop memory stores against the authenticated server API."""
import json
import sys
import os
import shutil
import subprocess
from pathlib import Path
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_memory_sync import paired

@pytest.mark.parametrize('restore_mode', ['rows', 'database'])
def test_two_desktops_retry_conflict_forget_and_account_switch(isolated_database,tmp_path,monkeypatch,restore_mode):
    if restore_mode == 'database' and not all(shutil.which(p) for p in ('pg_dump', 'pg_restore')):
        pytest.skip('PostgreSQL client tools required for full backup/restore')
    source=Path(os.environ.get('LUMEN_TEST_DESKTOP_FILES',str(Path(__file__).resolve().parents[2]/'lumen-search-qml/files')))
    if not (source/'memory_sync.py').exists():pytest.skip('Desktop memory adapter source required')
    monkeypatch.syspath_prepend(str(source))
    # Gio is provided by the distribution, not duplicated in the server environment.
    if '/usr/lib/python3.14/site-packages' not in sys.path:monkeypatch.syspath_prepend('/usr/lib/python3.14/site-packages')
    from lumen_i18n import tr
    from lumen_store import Store
    from lumen_memory import Memory
    import memory_sync as sync
    import lumen_connect as connector
    owner,user=account()
    _,first=paired(owner,['memory_sync']);_,second=paired(owner,['memory_sync'])
    configurations=[dict(server='https://memory.example.test',device_id=d['id'],token=d['token']) for d in (first,second)]
    # The sync adapter and the native memory service must see the same pairing.
    config_dir=tmp_path/'config'
    monkeypatch.setenv('XDG_CONFIG_HOME',str(config_dir))
    monkeypatch.setattr(connector,'CONFIG',config_dir/'lumen-server'/'connection.json')

    def pair(config):
        connector.save_private(connector.CONFIG,json.dumps(config))

    lose=[False]
    def request(config,path,body=None):
        client=TestClient(app,headers={'Authorization':'Bearer '+config['token']})
        try:response=client.get(path) if body is None else client.post(path,json=body)
        finally:client.close()
        if response.is_error:raise HTTPError(config['server'],response.status_code,'Synthetic API rejection',None,None)
        if lose[0] and path.startswith('/bridge/memories/') and body:
            lose[0]=False;raise OSError('Synthetic lost receipt after server commit')
        return response.json()
    monkeypatch.setattr(connector,'request',request)
    stores=[Store(tmp_path/'first'),Store(tmp_path/'second')]
    memories=[Memory(s) for s in stores]
    for index in range(2):
        pair(configurations[index]);memories[index].configure(True,True)
        sync.configure(stores[index],True,connector.connection_scope(connector.read_config()))
    first_memory,second_memory=memories
    original=first_memory.remember('Sprache','日本語で答えてください。',kind='preference')
    first_memory.remember('Project only','Must stay local',scope='/project-a')
    from tools_data import Library
    monkeypatch.setenv('LUMEN_TOOLS_DATA', str(tmp_path/'tools'))
    project=Library('workbench').create('Mapped project')
    folder=tmp_path/'project';folder.mkdir()
    project_copy=first_memory.project_configure(project=project,directory=str(folder),expected={},
        path=original['path'],revision=original['hash'])['copied']
    first_memory.allow(project_copy['path'],project_copy['hash'],True)
    assert project_copy['id']!=original['id']
    pair(configurations[0]);lose[0]=True
    with pytest.raises(OSError):sync.synchronize(stores[0])
    # A newer local edit after the uncertain first upload is not a server conflict.
    first_memory.write(original['path'],'# Sprache\n短く答えてください。',original['hash'])
    assert sync.synchronize(stores[0])['conflicts']==0
    server=request(connector.read_config(),'/bridge/memories')['items']
    assert len(server)==1 and '短く' in server[0]['body'] and not server[0]['confirmed']
    pair(configurations[1]);sync.synchronize(stores[1])
    copied=second_memory.scan()['notes'][0]
    assert copied['id']==original['id'] and '短く' in copied['text']
    old_copy=second_memory.book.raw(copied["path"])
    assert second_memory.eligible(str(tmp_path))==[]
    second_memory.allow(copied['path'],copied['hash'],True)
    assert len(second_memory.eligible(str(tmp_path)))==1
    pair(configurations[0])
    assert second_memory.eligible(str(tmp_path))==[]
    pair(configurations[1])
    # Independent edits never silently overwrite each other or enter AI context.
    second_memory.write(copied['path'],'# Sprache\nDesktop two',copied['hash'])
    pair(configurations[0])
    current=next(n for n in first_memory.scan()['notes'] if n['id']==original['id'])
    first_memory.write(current['path'],'# Sprache\nDesktop one',current['hash'])
    sync.synchronize(stores[0])
    pair(configurations[1])
    assert sync.synchronize(stores[1])['conflicts']==1
    assert 'Desktop two' in second_memory.book.read(copied['path'])['text']
    assert second_memory.eligible(str(tmp_path))==[]
    preview=sync.conflicts(stores[1],original['id'])
    with pytest.raises(ValueError):sync.resolve(stores[1],original['id'],True,preview['remote']['revision'],'stale')
    sync.resolve(stores[1],original['id'],True,preview['remote']['revision'],preview['local']['hash'])
    assert sync.synchronize(stores[1])['conflicts']==0
    assert 'Desktop one' in second_memory.book.read(copied['path'])['text']
    assert second_memory.eligible(str(tmp_path))==[] # importing a replacement is not AI consent
    # Then resolve the other direction with a new explicit operation.
    current=second_memory.book.read(copied['path'])
    second_memory.write(current['path'],'# Sprache\nMy resolved version',current['hash'])
    pair(configurations[0])
    current=first_memory.book.read(original['path'])
    first_memory.write(current['path'],'# Sprache\nOther new version',current['hash'])
    sync.synchronize(stores[0])
    pair(configurations[1])
    assert sync.synchronize(stores[1])['conflicts']==1
    preview=sync.conflicts(stores[1],original['id'])
    sync.resolve(stores[1],original['id'],False,preview['remote']['revision'],preview['local']['hash'])
    assert sync.synchronize(stores[1])['conflicts']==0
    assert 'My resolved version' in request(connector.read_config(),'/bridge/memories/'+original['id'])['body']
    durable=second_memory.remember('Durable','Older backup content')
    sync.synchronize(stores[1])
    backup=request(connector.read_config(),'/bridge/memories/'+durable['id'])
    if restore_mode == 'database':
        from psycopg.conninfo import conninfo_to_dict
        config=conninfo_to_dict(os.environ['LUMEN_DATABASE_URL'])
        # Refuse to restore anything except this test's disposable database.
        assert config['dbname'].startswith('lumen_case_')
        pg_env=dict(os.environ, PGDATABASE=config['dbname'], PGHOST=config['host'],
                    PGPORT=config['port'], PGUSER=config['user'], PGPASSWORD=config['password'])
        archive=tmp_path/'memory-backup.dump'
        subprocess.run(['pg_dump','--format=custom','--file',str(archive)],env=pg_env,check=True,capture_output=True)
    # A server tombstone removes the conflict as well as old local content.
    remote=request(connector.read_config(),'/bridge/memories/'+original['id'])
    owner.delete('/api/documents/'+original['id'],params={'revision':remote['revision']}).raise_for_status()
    assert request(connector.read_config(),'/bridge/memories/'+original['id'])['memory_meta']=={}
    assert sync.synchronize(stores[1])['conflicts']==0
    assert [n['id'] for n in second_memory.scan()['notes']]==[durable['id']]
    restored=second_memory.book.root/'old-copy.md'
    restored.write_bytes(old_copy)
    assert sync.synchronize(stores[1])['conflicts']==0
    assert [n['id'] for n in second_memory.scan()['notes']]==[durable['id']]
    # Forget also removes text from an upload whose acknowledgement was lost.
    pending=second_memory.remember('Pending','UNIQUE_SYNTHETIC_FORGOTTEN_TEXT')
    lose[0]=True
    with pytest.raises(OSError):sync.synchronize(stores[1])
    second_memory.forget(pending['path'],pending['hash'])
    choice=stores[1].setting('memory/sync-choice')
    assert 'UNIQUE_SYNTHETIC_FORGOTTEN_TEXT' not in str(stores[1].setting(sync.key(choice)))
    assert sync.synchronize(stores[1])['conflicts']==0
    assert request(connector.read_config(),'/bridge/memories/'+pending['id'])['deleted']
    # Restore the server while both desktop stores retain their newer local state.
    second_memory.write(durable['path'],'# Durable\nNewer local content',durable['hash'])
    sync.synchronize(stores[1])
    missing=second_memory.remember('After backup','Must survive a missing server row')
    sync.synchronize(stores[1])
    from database import connection
    if restore_mode == 'database':
        from database import close_pool
        close_pool()
        subprocess.run(['pg_restore','--clean','--if-exists','--single-transaction',
                        '--dbname',config['dbname'],str(archive)],env=pg_env,check=True,capture_output=True)
    else:
        with connection() as db:
            db.execute("UPDATE documents SET deleted=false,title='Sprache',body='Old forgotten backup',revision=1 WHERE id=%s",(original['id'],))
            db.execute('UPDATE documents SET title=%s,body=%s,revision=%s WHERE id=%s',(backup['title'],backup['body'],backup['revision'],durable['id']))
            db.execute('DELETE FROM documents WHERE id=%s',(missing['id'],))
            db.execute('DELETE FROM memory_operations WHERE user_id=%s',(user['id'],))
            db.execute("DELETE FROM events WHERE data_owner=%s AND payload->>'kind'='memory' AND id NOT IN (SELECT min(id) FROM events WHERE data_owner=%s AND payload->>'kind'='memory' GROUP BY payload->>'id')",(user['data_owner'],user['data_owner']))
            db.execute("DELETE FROM events WHERE data_owner=%s AND payload->>'id'=%s",(user['data_owner'],missing['id']))
    with pytest.raises(ValueError) as restored_server:
        sync.synchronize(stores[1])
    assert str(restored_server.value)==tr('Der Serverstand wurde zurückgesetzt. In den Abgleicheinstellungen „Vollständig vergleichen“ wählen.')
    sync.rescan(stores[1]);assert sync.synchronize(stores[1])['conflicts']==1
    assert request(connector.read_config(),'/bridge/memories/'+original['id'])['deleted']
    assert request(connector.read_config(),'/bridge/memories/'+missing['id'])['body']==missing['text']
    preview=sync.conflicts(stores[1],durable['id'])
    assert 'Newer local' in preview['local']['text'] and 'Older backup' in preview['remote']['body']
    sync.resolve(stores[1],durable['id'],False,preview['remote']['revision'],preview['local']['hash'])
    assert sync.synchronize(stores[1])['conflicts']==0
    assert 'Newer local' in request(connector.read_config(),'/bridge/memories/'+durable['id'])['body']
    oversized=second_memory.remember('Long local memory','x'*16001)
    with pytest.raises(ValueError,match='16.000|16,000'):sync.synchronize(stores[1])
    assert oversized['id'] not in stores[1].setting(sync.key(choice))['pending']
    assert second_memory.book.read(oversized['path'])['text']==oversized['text']
    # The existing choice cannot be reused after pairing another account.
    pair(dict(configurations[1],token='different-account-token'))
    with pytest.raises(ValueError):sync.synchronize(stores[1])
