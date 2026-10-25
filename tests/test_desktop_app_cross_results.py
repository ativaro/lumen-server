"""Knowing an owned task ID never widens another app's private cookie."""
from uuid import uuid4
import pytest
from test_desktop_app_scopes import app_client
from test_desktop_app_session import web
from test_desktop_audio import audio, scopes, connect, script


def test_compose_cookie_cannot_read_an_owned_audio_task(audio):
    scopes(audio.owner,audio.device,['media','translate','tasks','drive','artifacts'])
    audio.client=connect(audio.native,audio.user,audio.device)
    task,_=script(audio)
    client=app_client(audio.native,audio.user,audio.device,'compose')
    response=client.get('/api/tasks/'+task['id'])
    assert response.status_code in (403,404),response.text
