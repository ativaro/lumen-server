"""Knowing an owned task ID never widens another app's private cookie."""
from uuid import uuid4
import pytest
from test_code_project_runs import case, start, native_device
from test_desktop_app_scopes import app_client
from test_desktop_app_session import web
from test_desktop_audio import audio, scopes, connect, script


@pytest.mark.parametrize('app',['compose','projects'])
def test_other_app_cookie_cannot_read_an_owned_coding_task(case,app):
    owner,user,_,_,_,_=case
    run=start(case)
    device=native_device(owner,['code','translate','projects','tasks','artifacts'])
    native=web();native.headers['Authorization']='Bearer '+device['token']
    client=app_client(native,user,device,app)
    response=client.get('/api/tasks/'+str(run['task_id']))
    assert response.status_code in (403,404),response.text


def test_compose_cookie_cannot_read_an_owned_audio_task(audio):
    scopes(audio.owner,audio.device,['media','translate','tasks','drive','artifacts'])
    audio.client=connect(audio.native,audio.user,audio.device)
    task,_=script(audio)
    client=app_client(audio.native,audio.user,audio.device,'compose')
    response=client.get('/api/tasks/'+task['id'])
    assert response.status_code in (403,404),response.text
