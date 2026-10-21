"""A paired Projects window uses the ordinary, project-bound assistant."""
from contextlib import contextmanager
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

REVISION='desktop_project_revision'


def device(db,user,revision=None):
    try:
        return db.execute('SELECT lumen_lock_project_chat_device(%s,%s) AS revision',
                          (user['device_id'],revision)).fetchone()['revision']
    except (KeyError,InsufficientPrivilege):
        raise HTTPException(403,'Die ursprüngliche Projekt-Gerätefreigabe ist nicht mehr gültig.') from None


@contextmanager
def request(db,user):
    if user.get('desktop_app')!='projects':
        yield user
        return
    from .desktop_app_session import lock
    lock(db,user,'projects')
    revision=device(db,user)
    yield {'id':user['id'],'device_id':user['device_id'],REVISION:revision}
    lock(db,user,'projects');device(db,user,revision)


def task_guard(db,identity):
    from .desktop_app_session import origin
    try:
        return db.execute('SELECT lumen_lock_project_chat_task(%s,%s) AS bound',
                          (identity,origin())).fetchone()['bound']
    except InsufficientPrivilege:
        raise HTTPException(403,'Die ursprüngliche Projekt-Gerätefreigabe ist nicht mehr gültig.') from None


def bind(db,task,user):
    if REVISION not in user:return
    from .desktop_app_session import origin
    try:
        db.execute('SELECT lumen_bind_project_chat_task(%s,%s,%s,%s)',
                   (task['id'],user['device_id'],user[REVISION],origin()))
    except InsufficientPrivilege:
        raise HTTPException(403,'Das Projektgespräch kann nicht an diese Gerätefreigabe gebunden werden.') from None


def reader(db,user,*,area='tasks'):
    if area!='tasks':raise HTTPException(403,'Projektgespräche geben keine Dateien anderer Apps frei.')
    from .desktop_app_session import lock
    lock(db,user,'projects');device(db,user)


def read_task(db,identity,user,*,area='tasks'):
    reader(db,user,area=area)
    row=db.execute('SELECT t.actor_id,p.project_id FROM tasks t JOIN project_chat_contexts p ON p.task_id=t.id WHERE t.id=%s',
                   (identity,)).fetchone()
    if not row or row['actor_id']!=user['id']:
        raise HTTPException(404,'Dieses Gespräch gehört nicht zum Projekt.')
    from .project_collections import project
    project(db,row['project_id'])
    task_guard(db,identity)
    reader(db,user,area=area)
    return True


def followup(db,body,user):
    if not body.parent_id:raise HTTPException(403,'Bitte eine Frage im Projekt oder ein bestehendes Projektgespräch öffnen.')
    read_task(db,body.parent_id,user)
    from .jobs import submit
    with request(db,user) as principal:
        task=submit(body,principal,transaction=db)
        bind(db,task,principal)
    return task
