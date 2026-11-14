"""Project publishers must honor the shared transaction fence before changing data."""
from uuid import uuid4
import pytest
from fastapi import HTTPException
from database import connection
from test_auth import account
from test_project_collections import create
from test_projects import create as item


def snapshot(project,user):
    with connection() as db:
        result={}
        for table in ['project_collections','project_items','project_collection_links','project_collection_members','events']:
            column='id' if table=='project_collections' else 'project_id'
            result[table]=db.execute('SELECT to_jsonb(t) AS row FROM '+table+' t WHERE '+column+'=%s ORDER BY to_jsonb(t)::text',(project['id'],)).fetchall()
        result['web_links']=db.execute('SELECT to_jsonb(t) AS row FROM project_web_links t WHERE owner_id=%s ORDER BY id',(user['id'],)).fetchall()
        result['collections']=db.execute('SELECT id FROM project_collections WHERE owner_id=%s ORDER BY id',(user['id'],)).fetchall()
        result['tasks']=db.execute('SELECT id FROM tasks WHERE actor_id=%s ORDER BY id',(user['id'],)).fetchall()
    return result


