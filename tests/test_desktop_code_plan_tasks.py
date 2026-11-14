"""Pure Code suggestions retain fresh-insert provenance and live device authority."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

from database import connection
from server.code_app_access import request  # MANUAL
from server.code_app_access import bind_plan  # MANUAL
from task_oracle import submit
from task_oracle import TaskRequest
from test_desktop_code_delegation import environment


def prepared(user,actor):
    with connection(user['id']) as db,request(db,actor) as principal:
        task=submit(TaskRequest(kind='text_transform',prompt='Lumen Vorschlag',
                    idempotency_key='code-plan:'+str(uuid4())),principal,transaction=db)
        return bind_plan(db,task,principal)








