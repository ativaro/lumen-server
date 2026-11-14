"""A Code turn never provisions an execution environment; the runtime side is in test_rust_code_runtime_service.py."""
from pathlib import Path
from uuid import uuid4
import pytest


def test_truncated_native_response_cannot_be_reported_as_completed():
    from server.code_native_turns import completed_answer
    reply=dict(info=dict(finish='length'),parts=[dict(type='text',text='Incomplete source'),dict(type='reasoning',text='More planning')])
    with pytest.raises(RuntimeError,match='nicht abgeschlossen'):completed_answer(reply)
    reply['info']['finish']='stop'
    assert completed_answer(reply)=='Incomplete source'


@pytest.mark.parametrize('parts', [[], [{'type': 'reasoning', 'text': 'Internal reasoning'}], [{'type': 'text', 'text': '  \n'}], [{'type': 'tool', 'state': {'status': 'completed'}}], [{'type': 'text', 'text': 'Synthetic context', 'synthetic': True}]])
def test_native_response_without_public_answer_is_not_completed(parts):
    from server.code_native_turns import completed_answer
    with pytest.raises(RuntimeError, match='keine abschließende Antwort'):
        completed_answer(dict(info=dict(finish='stop'), parts=parts))


@pytest.mark.parametrize('mode', ['plan', 'build'])
def test_native_code_uses_normal_shared_skills_without_execution_grants(monkeypatch, mode):
    from contextlib import contextmanager
    from unittest.mock import MagicMock
    from server import engine, native_tools, code_native_turns as turns
    seen = {}
    class Opened(Exception): pass
    turn = dict(entry_id=uuid4(), mode=mode, session_id='ses_skilltest')
    db = MagicMock()
    db.__enter__.return_value.execute.return_value.fetchone.return_value = turn
    monkeypatch.setattr(turns, 'connection', lambda *a: db)
    monkeypatch.setattr(turns, 'task_origin', lambda *a: None)
    monkeypatch.setattr(turns, 'session_materials', lambda *a, **k: [])
    monkeypatch.setattr(engine, 'load_config', lambda *a: dict(model='test/model', base_url='https://provider.test/v1'))
    @contextmanager
    def binding(*a, **k):
        yield dict(port=1234, url='http://127.0.0.1:1234/mcp', token='synthetic', remote_mcp={})
    monkeypatch.setattr(native_tools, 'binding', binding)
    def runtime(actor, entry, method, action, payload=None):
        if action == 'execution': return dict(available=False, target='', items=[])
        assert action == 'open'
        seen.update(payload['configuration'])
        raise Opened()
    monkeypatch.setattr(turns, 'runtime', runtime)
    with pytest.raises(Opened):
        turns.process(dict(id=uuid4(), actor_id=uuid4(), attachments=[], prompt='Edit the real file'), lambda: None, lambda *a: None)
    assert seen['skills']['paths'] == ['/runner/skills/lumen-code', '/runner/skills/lumen-service-access', '/runner/skills/lumen-browser']
    for path in seen['skills']['paths']:
        name=path.rsplit('/', 1)[1]
        assert (Path('server/skills') / name / 'SKILL.md').is_file()
    assert seen['permission']['bash'] == 'deny'
    assert seen['permission']['external_directory'] == 'deny'
    if mode == 'plan': assert seen['permission']['edit'] == 'deny'
    assert 'lumen-code' in seen['agent']['lumen-code']['prompt']
    assert 'public progress' in seen['agent']['lumen-code']['prompt']
    assert 'final answer' in seen['agent']['lumen-code']['prompt']
