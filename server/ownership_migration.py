"""One-time operator checks and proved connector provenance for ownership cutover."""
import json
import os
from pathlib import Path
import stat

from cryptography.fernet import Fernet, InvalidToken
from psycopg import sql

from .data_ownership import DataOwner


def require_cutover(db, confirmed):
    if not db.execute('SELECT EXISTS(SELECT 1 FROM users) AS populated').fetchone()['populated']:
        return
    if confirmed is not True:
        raise RuntimeError('Existing data requires an explicit ownership_cutover=True operator migration after backup and API/worker drain.')
    if db.execute("""SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
                  AND pid<>pg_backend_pid() AND backend_type='client backend' LIMIT 1""").fetchone():
        raise RuntimeError('Ownership cutover requires every other database client to be stopped; API/worker drain is incomplete.')


def existing_service_cipher():
    """Read the existing key only; migration must never create or replace it."""
    path=Path(os.getenv('LUMEN_SERVICE_KEY_FILE','.runtime/service-keys/key'))
    try:
        with path.open('rb') as source:
            info=os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size>1024:
                raise ValueError()
            return Fernet(source.read(1025))
    except (OSError,ValueError):
        raise RuntimeError('Ownership migration requires the original private service key; restore the complete server backup.') from None


def migrate_connector_owners(db):
    bindings={
        'mail_accounts':('id','user_id','workspace_id','imap_target','smtp_target','address'),
        'calendar_accounts':('id','user_id','workspace_id','target_id','path'),
        'service_access':('id','user_id','workspace_id','revision','origin'),
    }
    rows=[]
    for table in bindings:
        query=sql.SQL('''SELECT target.*,source.data_owner AS expected_owner FROM {} target
            LEFT JOIN pg_temp.lumen_owner_cut_map source ON source.id=target.workspace_id
            WHERE target.config_cipher<>'' OR NOT target.revoked FOR UPDATE OF target''').format(sql.Identifier(table))
        rows.extend((table,row) for row in db.execute(query).fetchall())
    if not rows:
        return
    cipher=existing_service_cipher()
    for table,row in rows:
        try:
            owner=row['data_owner']
            if not isinstance(owner,DataOwner) or row['expected_owner']!=owner:
                raise ValueError()
            cfg=json.loads(cipher.decrypt(row['config_cipher'].encode()))
            if (not isinstance(cfg,dict) or 'data_owner' in cfg
                    or any(str(cfg[key])!=str(row[key]) for key in bindings[table])):
                raise ValueError()
            # These two account creators only ever accepted the caller's private destination.
            if table!='service_access' and (owner.user_id!=row['user_id'] or owner.project_id is not None):
                raise ValueError()
            cfg.pop('workspace_id')
            cfg['data_owner']=str(owner)
            encrypted=cipher.encrypt(json.dumps(cfg).encode()).decode()
        except (InvalidToken,ValueError,KeyError,TypeError,UnicodeError,AttributeError):
            raise RuntimeError('Connector ownership provenance could not be verified; no migration was committed.') from None
        db.execute(sql.SQL('UPDATE {} SET config_cipher=%s WHERE id=%s').format(sql.Identifier(table)),
                   (encrypted,row['id']))
