"""Setup never exposes or tests another user's execution targets."""
from server.db import connection
from test_auth import account


def test_execution_check_authorizes_before_and_after_probe(isolated_database, code_runtime):
    owner, user = account()
    foreign, _ = account()
    entry = owner.post('/api/code-library', json={'kind':'code','title':'SSH setup'}).json()
    path = '/api/code-library/'+entry['id']+'/runtime/execution/check'
    calls = code_runtime.calls
    code_runtime.reply = lambda method, path, body: (200, {'target':'builder','ready':True})
    assert foreign.post(path,json={'target':'builder'}).status_code in (403,404)
    assert calls == []
    response = owner.post(path,json={'target':'builder'})
    assert response.status_code == 200, response.text
    assert response.json() == {'target':'builder','ready':True}
    assert calls[0]['owner'] == str(user['id'])
    assert (calls[0]['method'], calls[0]['path'], calls[0]['body']) == ('POST','execution-check',{'target':'builder'})

    def revoke(*args):
        with connection(user['id']) as db:
            db.execute('UPDATE code_library SET archived=true WHERE id=%s',(entry['id'],))
        return 200, {'target':'builder','ready':True}
    code_runtime.reply = revoke
    assert owner.post(path,json={'target':'builder'}).status_code in (403,404,409)


def test_execution_check_refuses_arbitrary_host_parameters(isolated_database, code_runtime):
    owner, _ = account()
    entry = owner.post('/api/code-library',json={'kind':'code','title':'SSH setup'}).json()
    path='/api/code-library/'+entry['id']+'/runtime/execution/check'
    assert owner.post(path,json={'target':'builder','host':'127.0.0.1'}).status_code == 422
    assert owner.post(path,json={'target':'../other-user'}).status_code == 422
    assert code_runtime.calls == []
