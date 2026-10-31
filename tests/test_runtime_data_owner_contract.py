"""Offline runtime boundaries; no database, model, server or credentials are loaded."""
import ast
from contextlib import nullcontext
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Literal
import unittest
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from server.data_ownership import DataOwner

ROOT = Path(__file__).parents[1] / 'server'


def definition(module, names, **values):
    nodes = [node for node in ast.parse((ROOT / module).read_text()).body if getattr(node, 'name', None) in names]
    for node in nodes:node.decorator_list = []
    namespace = dict(__package__='server', UUID=UUID, DataOwner=DataOwner, HTTPException=HTTPException,
                     Depends=lambda value: None, current_user=lambda: None, **values)
    source = ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*nodes],type_ignores=[])
    exec(compile(ast.fix_missing_locations(source), str(ROOT / module), 'exec'), namespace)
    return namespace


class Database:
    def __init__(self, *answers):self.answers=iter(answers);self.calls=[]
    def execute(self, query, args=()):
        self.calls.append((query,args))
        return SimpleNamespace(fetchone=lambda:next(self.answers))


class RuntimeOwnershipTests(unittest.TestCase):
    def test_user_creation_inserts_one_user_and_returns_its_direct_personal_owner(self):
        import uuid
        db=Database()
        create=definition('identity.py',{'create_user'},uuid=uuid,passwords=SimpleNamespace(hash=lambda value:'synthetic-hash'))['create_user']
        user=create('  USER@TEST.INVALID  ','Synthetic','a sufficiently long synthetic phrase',db=db)
        self.assertEqual(user['data_owner'],DataOwner(user['id']))
        self.assertEqual(len(db.calls),1)
        query,args=db.calls[0]
        self.assertIn('INSERT INTO users',query)
        self.assertEqual(args[:3],(user['id'],'user@test.invalid','Synthetic'))

    def test_internal_task_owner_is_typed_and_public_task_request_has_no_owner_selector(self):
        models=definition('jobs.py',{'TaskRequest','NewTask'},BaseModel=BaseModel,Field=Field,ConfigDict=ConfigDict,
                          Literal=Literal,ContextRef=dict,Choice=str,Recipe=dict)
        for name in ('TaskRequest','NewTask'):models[name].model_rebuild(_types_namespace=models)
        fields=dict(prompt='Synthetic request',idempotency_key='own-operation')
        owner=DataOwner(uuid4(),uuid4())
        self.assertEqual(models['NewTask'](**fields,data_owner=owner).data_owner,owner)
        with self.assertRaises(ValidationError):models['NewTask'](**fields,data_owner=uuid4())
        for name in ('data_owner','workspace_id','workspace'):
            with self.subTest(field=name),self.assertRaises(ValidationError):models['TaskRequest'](**fields,**{name:owner})

    def test_mobile_source_guard_receives_the_internal_owner_value_not_its_json_array(self):
        import hashlib
        import json
        import sys
        from types import ModuleType
        from unittest.mock import patch
        models=definition('jobs.py',{'TaskRequest','NewTask'},BaseModel=BaseModel,Field=Field,ConfigDict=ConfigDict,
                          Literal=Literal,ContextRef=dict,Choice=str,Recipe=dict)
        for name in ('TaskRequest','NewTask'):models[name].model_rebuild(_types_namespace=models)
        owner=DataOwner(uuid4())
        task=models['NewTask'](prompt='Synthetic mobile request',idempotency_key='own-mobile-operation',data_owner=owner)
        seen=[]
        mobile=ModuleType('server.mobile_devices')
        mobile.task_sources=lambda db,value:seen.append(value)
        mobile.AUDIO_KINDS=mobile.PHOTO_KINDS=()
        request=definition('jobs.py',{'_request','request_fingerprint'},resolve_task=lambda body,user:body,access=lambda *args:None,
                           connection=lambda identity:nullcontext(Database()),check_private_sources=lambda *args:None,
                           hashlib=hashlib,json=json)['_request']
        with patch.dict(sys.modules,{'server.mobile_devices':mobile}):
            request(task,dict(id=owner.user_id,device_id=uuid4(),device_kind='mobile'))
        self.assertIs(seen[0]['data_owner'],task.data_owner)

    def test_device_actor_gets_its_user_owner_and_never_exposes_a_container(self):
        actor,device=uuid4(),uuid4()
        db=Database(dict(id=actor,name='Synthetic'),dict(device_id=device,capabilities=['desktop']))
        token_user=definition('devices.py',{'token_user'},connection=lambda:nullcontext(db),digest=lambda value:'synthetic-digest')['token_user']
        result=token_user('synthetic-token')
        self.assertEqual(result['data_owner'],DataOwner(actor))
        self.assertEqual(db.calls[-1][1],(device,))
        self.assertIn('FOR SHARE OF u',db.calls[0][0])
        self.assertIn('FOR UPDATE',db.calls[1][0])
        public=definition('jobs.py',{'public_task'})['public_task']
        self.assertTrue({'data_owner','owner_user_id','owner_project_id'}.isdisjoint(public({**result,
            'owner_user_id':actor,'owner_project_id':None})))
        file=definition('files.py',{'public_file'})['public_file']
        self.assertEqual(file(dict(id=device,data_owner=DataOwner(actor),owner_user_id=actor,owner_project_id=None)),{'id':device})

    def test_revoked_or_unavailable_device_and_wrong_backup_grant_stop_before_last_seen(self):
        for answers,backup,code in (((None,),False,401),((dict(id=uuid4()),None),False,401),
                                  ((dict(id=uuid4()),dict(device_id=uuid4(),capabilities=['desktop'])),True,403)):
            db=Database(*answers)
            token_user=definition('devices.py',{'token_user'},connection=lambda:nullcontext(db),digest=lambda value:'synthetic-digest')['token_user']
            with self.assertRaises(HTTPException) as error:token_user('synthetic-token',backup=backup)
            self.assertEqual(error.exception.status_code,code)
            self.assertEqual(len(db.calls),len(answers))

    def test_me_uses_the_direct_actor_role_and_removes_internal_owner_from_response(self):
        actor=uuid4()
        for role,expected in (('manager',True),(None,False)):
            db=Database({'role':role})
            me=definition('auth.py',{'me'},connection=lambda identity:nullcontext(db))['me']
            result=me(dict(id=actor,admin=False,data_owner=DataOwner(actor)))
            self.assertEqual(db.calls[0][1],(DataOwner(actor),))
            self.assertEqual(result['can_create'],expected)
            self.assertNotIn('data_owner',result['user'])

    def test_runtime_sql_cannot_reintroduce_workspace_or_membership_tables(self):
        for name in ('identity.py','auth.py','devices.py','jobs.py','desktop_actions.py','worker.py','handoffs.py',
                     'files.py','audio_app_access.py','inbox.py','calendar.py','remote_mcp.py','memory_learner.py','photo_locked.py'):
            for node in ast.walk(ast.parse((ROOT/name).read_text())):
                if isinstance(node,ast.Constant) and isinstance(node.value,str):
                    with self.subTest(module=name,line=node.lineno):
                        self.assertIsNone(re.search(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+(?:public\.)?(?:workspaces|memberships)\b',node.value,re.I))
                        self.assertIsNone(re.search(r'data_owner\s*=\s*ANY\(%s::uuid\[\]',node.value,re.I))


if __name__=='__main__':unittest.main()
