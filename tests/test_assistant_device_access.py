"""Explicit device control reaches the existing outbound-only diagnostic queue."""
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server.app import app
from server import assistant_tools as tools
from server.db import connection
from test_auth import account
from test_assistant_tools import task_for
from test_vault_remote_unlock import mobile


@pytest.fixture(autouse=True)
def isolate(isolated_database):
    pass


def desktop(owner, person):
    d=owner.post('/api/devices',json=dict(name='Synthetic desktop',capabilities=['desktop','system_read'])).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+d['token']})
    native.get('/bridge/me').raise_for_status()
    return d,native


def mobile_task(phone, person):
    profile=phone.get('/api/me').json()['user']
    return {**task_for(person),'tool_device_id':UUID(profile['device_id'])}


def test_mobile_explicit_device_control_can_request_and_read_fresh_diagnostics():
    owner,person=account();d,native=desktop(owner,person);phone=mobile(person)
    task=mobile_task(phone,person)
    names={r['name'] for r in tools.catalogue(task)}
    assert {'lumen_devices_list','lumen_desktop_diagnose','lumen_desktop_diagnostic_result'}<=names
    devices=tools.invoke(task,'lumen_devices_list',{},uuid4())
    assert len(devices)==1 and devices[0]['id']==d['id'] and devices[0]['recently_seen']
    request=tools.invoke(task,'lumen_desktop_diagnose',{'id':d['id']},uuid4())
    action=request['actions'][0];route='/bridge/actions/'+action['id']
    assert native.post(route,json=dict(state='claimed',revision=1)).status_code==200
    snapshot=dict(measured=datetime.now(timezone.utc).isoformat(),cores=4,cpu=12,memory_total=16000,memory_used=5000)
    native.post(route,json=dict(state='completed',revision=2,result=snapshot)).raise_for_status()
    found=tools.invoke(task,'lumen_desktop_diagnostic_result',{'id':request['id']},uuid4())
    assert found['actions'][0]['result']['cpu']==12 and found['actions'][0]['state']=='completed'
    access='/api/devices/'+str(task['tool_device_id'])+'/data-access'
    rights=owner.get(access).json()
    owner.put(access,json=dict(areas=[a for a in rights['areas'] if a!='device_control'],revision=rights['revision'])).raise_for_status()
    assert 'lumen_devices_list' not in {r['name'] for r in tools.catalogue(task)}
    with pytest.raises(HTTPException):tools.invoke(task,'lumen_desktop_diagnostic_result',{'id':request['id']},uuid4())


def test_offline_target_and_foreign_device_never_create_requests():
    owner,person=account();d,native=desktop(owner,person)
    other,stranger=account();foreign,_=desktop(other,stranger)
    with connection() as db:db.execute("UPDATE devices SET last_seen=now()-interval '10 minutes' WHERE id=%s",(d['id'],))
    value=tools.invoke(task_for(person),'lumen_desktop_diagnose',{'id':d['id']},uuid4())
    assert value['state']=='unreachable'
    with pytest.raises(HTTPException):tools.invoke(task_for(person),'lumen_desktop_diagnose',{'id':foreign['id']},uuid4())
    assert native.get('/bridge/actions').json()==[]


def test_paired_desktop_needs_device_control_before_targeting_another_desktop():
    owner,person=account();target,_=desktop(owner,person)
    caller=owner.post('/api/devices',json=dict(name='Synthetic caller',capabilities=['tasks','desktop'])).json()
    task={**task_for(person),'tool_device_id':UUID(caller['id'])}
    assert tools.invoke(task,'lumen_devices_list',{},uuid4())==[]
    with pytest.raises(HTTPException):tools.invoke(task,'lumen_desktop_diagnose',{'id':target['id']},uuid4())
    owner.put('/api/devices/'+caller['id']+'/permissions',json=dict(capabilities=['tasks','desktop','device_control'])).raise_for_status()
    result=tools.invoke(task,'lumen_desktop_diagnose',{'id':target['id']},uuid4())
    assert result['actions'][0]['device_id']==target['id']
