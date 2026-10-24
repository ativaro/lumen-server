"""Real PostgreSQL operator gate and encrypted-provenance cutover checks."""
import hashlib
import json
import os
from uuid import uuid4

from cryptography.fernet import Fernet
import psycopg
from psycopg.rows import dict_row
import pytest

from server.data_ownership import DataOwner, register_owner
from server.db import migrate as run_migration
from test_ownership_migrations import legacy_database, seed_legacy


def payload_digest(value,owner_key):
    return hashlib.sha256(json.dumps({k:v for k,v in value.items() if k!=owner_key},sort_keys=True).encode()).digest()


def seed_connectors(db,c,tmp_path,monkeypatch):
    key=tmp_path/'existing-service-key'
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(key))
    cipher=Fernet(key.read_bytes())
    targets={protocol:uuid4() for protocol in ('imap','smtp','caldav')}
    for protocol,identity in targets.items():
        db.execute("INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,%s,443,%s,'ssl')",
                   (identity,protocol+'.example.invalid',protocol))
    metadata=[]
    for kind in ('mail','calendar','service','remote_mcp'):
        identity=uuid4()
        cfg=dict(id=str(identity),user_id=str(c.owner),workspace_id=str(c.scopes[0]),
                 title='Kept title',username='Synthetic',password='synthetic-credential-ä')
        if kind=='mail':
            cfg.update(imap_target=str(targets['imap']),smtp_target=str(targets['smtp']),address='synthetic@example.invalid')
            table='mail_accounts'
        elif kind=='calendar':
            cfg.update(target_id=str(targets['caldav']),path='/unchanged/calendar/')
            table='calendar_accounts'
        else:
            cfg.pop('password')
            cfg.update(revision=7,origin='https://example.invalid',token_id='synthetic-id',token_secret='synthetic-token',
                       auth='bearer',always_on=False,operations=[dict(id='kept',method='GET',path='/unchanged')])
            if kind=='remote_mcp':
                cfg.update(kind='remote_mcp',url='https://example.invalid/secret-path',headers={'Authorization':'synthetic-header'},
                           enabled=True,allow_tools=True,allow_plaintext=False,opaque_consent={'hash':'b'*64,'approved':False})
            table='service_access'
        encrypted=cipher.encrypt(json.dumps(cfg).encode()).decode()
        if kind=='mail':
            db.execute('''INSERT INTO mail_accounts(id,user_id,workspace_id,title,address,config_cipher,imap_target,smtp_target)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''',
                (identity,c.owner,c.scopes[0],cfg['title'],cfg['address'],encrypted,targets['imap'],targets['smtp']))
        elif kind=='calendar':
            db.execute('''INSERT INTO calendar_accounts(id,user_id,workspace_id,title,target_id,path,config_cipher)
                VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                (identity,c.owner,c.scopes[0],cfg['title'],targets['caldav'],cfg['path'],encrypted))
        else:
            db.execute('''INSERT INTO service_access(id,user_id,workspace_id,title,origin,config_cipher,revision)
                VALUES(%s,%s,%s,%s,%s,%s,7)''',(identity,c.owner,c.scopes[0],cfg['title'],cfg['origin'],encrypted))
        metadata.append((table,identity,encrypted,payload_digest(cfg,'workspace_id')))
    return key,metadata


def test_existing_accounts_without_sessions_need_explicit_drained_operator(legacy_database,tmp_path,monkeypatch):
    from psycopg import sql
    db=legacy_database
    c=seed_legacy(db)
    key,metadata=seed_connectors(db,c,tmp_path,monkeypatch)
    key_digest=hashlib.sha256(key.read_bytes()).digest()
    assert db.execute('SELECT count(*) FROM sessions').fetchone()[0]==0
    with pytest.raises(RuntimeError,match='explicit ownership_cutover=True'):
        run_migration()
    assert db.execute("SELECT to_regclass('workspaces')").fetchone()[0]=='workspaces'
    assert db.execute("SELECT count(*) FROM schema_migrations WHERE version LIKE '158%'").fetchone()[0]==0
    with pytest.raises(RuntimeError,match='every other database client'):
        run_migration(ownership_cutover=True)  # This fixture's idle connection is still a real client.
    db.close()
    run_migration(ownership_cutover=True)
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'],row_factory=dict_row) as current:
        register_owner(current)
        from server import inbox,calendar,service_access
        readers={'mail_accounts':inbox.credentials,'calendar_accounts':calendar.credentials,'service_access':service_access.config}
        for table,identity,original,digest in metadata:
            row=current.execute(sql.SQL('SELECT * FROM {} WHERE id=%s').format(sql.Identifier(table)),(identity,)).fetchone()
            value=readers[table](row)  # Actual product reader verifies the new provenance.
            assert 'workspace_id' not in value
            assert value['data_owner']==str(DataOwner(c.owner))
            assert row['data_owner']==DataOwner(c.owner)
            assert payload_digest(value,'data_owner')==digest
            assert row['config_cipher']!=original
            if table=='service_access':
                assert row['revision']==7 and row['origin']=='https://example.invalid'
    assert hashlib.sha256(key.read_bytes()).digest()==key_digest
    run_migration()  # Later ordinary starts require no persistent operator bypass.


@pytest.mark.parametrize('failure',['missing_key','wrong_key','unmapped_config'])
def test_failed_cipher_provenance_rolls_back_entire_cut_without_new_key(legacy_database,tmp_path,monkeypatch,failure):
    from psycopg import sql
    db=legacy_database
    c=seed_legacy(db)
    key,metadata=seed_connectors(db,c,tmp_path,monkeypatch)
    if failure=='missing_key':
        key.unlink()
    elif failure=='wrong_key':
        key.write_bytes(Fernet.generate_key())
    else:
        table,identity,encrypted,_=metadata[-1]
        cipher=Fernet(key.read_bytes())
        cfg=json.loads(cipher.decrypt(encrypted.encode()))
        cfg['workspace_id']=str(uuid4())
        encrypted=cipher.encrypt(json.dumps(cfg).encode()).decode()
        db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',(encrypted,identity))
        metadata[-1]=(table,identity,encrypted,metadata[-1][3])
    db.close()
    with pytest.raises(RuntimeError,match='original private service key|provenance could not be verified'):
        run_migration(ownership_cutover=True)
    if failure=='missing_key':
        assert not key.exists()
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as check:
        assert check.execute("SELECT to_regclass('workspaces')").fetchone()[0]=='workspaces'
        assert check.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND column_name='data_owner'").fetchone()[0]==0
        for table,identity,encrypted,_ in metadata:
            actual=check.execute(sql.SQL('SELECT config_cipher FROM {} WHERE id=%s').format(sql.Identifier(table)),(identity,)).fetchone()[0]
            assert hashlib.sha256(actual.encode()).digest()==hashlib.sha256(encrypted.encode()).digest()


def test_fresh_database_migrates_without_operator_flag(isolated_database):
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
        assert db.execute('SELECT count(*) FROM users').fetchone()[0]==0
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version='159_remove_workspace_entities.sql'").fetchone()
