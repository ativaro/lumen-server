"""Historical ACL fixtures, independent of removed product creation endpoints."""
from uuid import uuid4
from server.db import connection


def shared_library(owner, guest, *, personal=False):
    user = owner.get('/api/me').json()['user']
    with connection() as db:
        if personal:
            identity=db.execute('SELECT id FROM workspaces WHERE owner_id=%s AND private',(user['id'],)).fetchone()['id']
        else:
            identity=uuid4()
            db.execute("INSERT INTO workspaces(id,title,owner_id,private) VALUES(%s,'Historical photos',%s,false)",(identity,user['id']))
            db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(identity,user['id']))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')",(identity,guest['id']))
    return str(identity)


def revoke(identity, guest):
    with connection() as db:
        db.execute('DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s',(identity,guest['id']))
