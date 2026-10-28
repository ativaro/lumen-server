import urllib.error
from types import SimpleNamespace

import pytest

from server.code_runner import Handler


@pytest.mark.parametrize('error,status', [
    (urllib.error.URLError('private upstream detail'), 503),
    (TimeoutError('private upstream detail'), 503),
    (urllib.error.HTTPError('private-url', 401, 'private detail', {}, None), 401),
    (RuntimeError('private upstream detail'), 500),
])
def test_runtime_transport_errors_are_classified_without_replaying(error, status):
    calls, replies = [], []
    def route():
        calls.append(True)
        raise error
    handler = SimpleNamespace(route=route, json=lambda code, body: replies.append((code, body)))
    Handler.handle_route(handler)
    assert len(calls) == 1
    assert replies[0][0] == status
    assert 'private' not in str(replies[0][1])


def test_disconnected_client_does_not_receive_another_response():
    def route(): raise BrokenPipeError()
    handler = SimpleNamespace(route=route, json=lambda *args: pytest.fail('Client is disconnected'))
    Handler.handle_route(handler)
