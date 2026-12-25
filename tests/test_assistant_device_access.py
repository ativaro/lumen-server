"""Explicit device control decides which desktops a run sees and may wake."""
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


def test_mobile_explicit_device_control_shows_the_desktops_and_ends_with_the_grant():
    owner,person=account();d,_=desktop(owner,person);phone=mobile(person)
    task=mobile_task(phone,person)
    offered={'lumen_devices_list','lumen_desktop_wake'}
    assert offered<={r['name'] for r in tools.catalogue(task)}
    devices=tool(task,'lumen_devices_list',{})
    assert len(devices)==1 and devices[0]['id']==d['id'] and devices[0]['recently_seen']
    access='/api/devices/'+str(task['tool_device_id'])+'/data-access'
    rights=owner.get(access).json()
    owner.put(access,json=dict(areas=[a for a in rights['areas'] if a!='device_control'],revision=rights['revision'])).raise_for_status()
    # The run that had device control ends with the grant; a new phone run is not offered it.
    with pytest.raises(HTTPException):tools.catalogue(task)
    assert not offered&{r['name'] for r in tools.catalogue(mobile_task(phone,person))}


def test_a_foreign_device_is_never_woken():
    owner,person=account();desktop(owner,person)
    other,stranger=account();foreign,native=desktop(other,stranger)
    with pytest.raises(HTTPException):tool(task_for(person),'lumen_desktop_wake',{'id':foreign['id']})
    assert native.get('/bridge/actions').json()==[]


def test_paired_desktop_needs_device_control_before_targeting_another_desktop():
    owner,person=account();target,_=desktop(owner,person)
    caller=owner.post('/api/devices',json=dict(name='Synthetic caller',capabilities=['tasks','desktop'])).json()
    task=task_for(person,UUID(caller['id']))
    assert [row['id'] for row in tool(task,'lumen_devices_list',{})]==[caller['id']]  # itself, never the other one
    with pytest.raises(HTTPException) as refused:tool(task,'lumen_desktop_wake',{'id':target['id']})
    assert refused.value.status_code==403,refused.value.detail
    owner.put('/api/devices/'+caller['id']+'/permissions',json=dict(capabilities=['tasks','desktop','device_control'])).raise_for_status()
    assert target['id'] in {row['id'] for row in tool(task,'lumen_devices_list',{})}
