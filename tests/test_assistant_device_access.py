"""Explicit device control reaches the existing outbound-only diagnostic queue."""
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from gateway_app import app
import tool_dispatch as tools
from database import connection
from test_auth import account
from test_assistant_tools import task_for
from native_worker import tool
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
    return task_for(person,UUID(profile['device_id']))


def test_mobile_explicit_device_control_can_request_and_read_fresh_diagnostics():
    owner,person=account();d,native=desktop(owner,person);phone=mobile(person)
    task=mobile_task(phone,person)
    names={r['name'] for r in tools.catalogue(task)}
    assert {'lumen_devices_list','lumen_desktop_diagnose','lumen_desktop_diagnostic_result'}<=names
    devices=tool(task,'lumen_devices_list',{})
    assert len(devices)==1 and devices[0]['id']==d['id'] and devices[0]['recently_seen']
    request=tool(task,'lumen_desktop_diagnose',{'id':d['id']})
    action=request['actions'][0];route='/bridge/actions/'+action['id']
    assert native.post(route,json=dict(state='claimed',revision=1)).status_code==200
    snapshot=dict(measured=datetime.now(timezone.utc).isoformat(),cores=4,cpu=12,memory_total=16000,memory_used=5000)
    native.post(route,json=dict(state='completed',revision=2,result=snapshot)).raise_for_status()
    found=tool(task,'lumen_desktop_diagnostic_result',{'id':request['id']})
    assert found['actions'][0]['result']['cpu']==12 and found['actions'][0]['state']=='completed'
    access='/api/devices/'+str(task['tool_device_id'])+'/data-access'
    rights=owner.get(access).json()
    owner.put(access,json=dict(areas=[a for a in rights['areas'] if a!='device_control'],revision=rights['revision'])).raise_for_status()
    # The run that used device control ends with the grant; a new phone run is not offered it.
    with pytest.raises(HTTPException):tools.catalogue(task)
    fresh=mobile_task(phone,person)
    assert 'lumen_devices_list' not in {r['name'] for r in tools.catalogue(fresh)}
    with pytest.raises(HTTPException):tool(fresh,'lumen_desktop_diagnostic_result',{'id':request['id']})


def test_offline_target_and_foreign_device_never_create_requests():
    owner,person=account();d,native=desktop(owner,person)
    other,stranger=account();foreign,_=desktop(other,stranger)
    with connection() as db:db.execute("UPDATE devices SET last_seen=now()-interval '10 minutes' WHERE id=%s",(d['id'],))
    value=tool(task_for(person),'lumen_desktop_diagnose',{'id':d['id']})
    assert value['state']=='unreachable'
    with pytest.raises(HTTPException):tool(task_for(person),'lumen_desktop_diagnose',{'id':foreign['id']})
    assert native.get('/bridge/actions').json()==[]


def test_paired_desktop_needs_device_control_before_targeting_another_desktop():
    owner,person=account();target,_=desktop(owner,person)
    caller=owner.post('/api/devices',json=dict(name='Synthetic caller',capabilities=['tasks','desktop'])).json()
    task=task_for(person,UUID(caller['id']))
    assert tool(task,'lumen_devices_list',{})==[]
    with pytest.raises(HTTPException):tool(task,'lumen_desktop_diagnose',{'id':target['id']})
    owner.put('/api/devices/'+caller['id']+'/permissions',json=dict(capabilities=['tasks','desktop','device_control'])).raise_for_status()
    result=tool(task,'lumen_desktop_diagnose',{'id':target['id']})
    assert result['actions'][0]['device_id']==target['id']
