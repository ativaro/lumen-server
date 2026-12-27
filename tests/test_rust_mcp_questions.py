"""A connected service asks the person in the middle of a call (MCP elicitation, both protocol versions): the question is
a card of the run, the run waits, her answer goes with the same call made again, and the service is never answered about
anything she has not seen. The service is the local TLS peer of `test_rust_mcp_watch`; no provider is reached."""
import json
import threading
from uuid import uuid4

import httpx
import pytest

from database import connection
import native_worker
from test_auth import account
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer
from test_run_continuity import connected, folder, keep
from test_taskexec import submit

ORDER = {'to': 'lager@example.test', 'value': 1}
MESSAGE = '**To:** lager@example.test\nSubject: Stand'
CHOICE = {'type': 'object', 'required': ['approval_choice'], 'properties': {'approval_choice': {
    'type': 'string', 'title': 'Send this message?', 'enum': ['ALLOW_ONCE', 'ALLOW_TOOL_ALWAYS', 'DENY_ONCE'],
    'enumNames': ['Allow once', 'Always allow this tool', "Don't allow"]}}}
ENGINE_CAN = {'elicitation': {'form': {}, 'url': {}}}


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def asking(peer, schema=CHOICE):
    """The service asks before it writes, as each protocol version does it."""
    peer.update(answers=[], cancelled=[], capabilities=[], asked=0, schema=schema, message=MESSAGE, settled=threading.Event())

    def hook(handler, value):
        method = value.get('method')

        def send(status, body=None):
            payload = b'' if body is None else json.dumps(body).encode()
            handler.send_response(status)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)

        def result(body):
            return {'jsonrpc': '2.0', 'id': value['id'], 'result': body}

        def carry_out(choice):
            if choice.get('approval_choice') == 'DENY_ONCE':
                return {'content': [{'type': 'text', 'text': 'UserDeniedAction'}], 'isError': True}
            peer.setdefault('writes', []).append(value['params']['arguments'])
            return {'content': [{'type': 'text', 'text': 'Written'}], 'isError': False}

        if method == 'initialize':
            peer['capabilities'].append(value['params']['capabilities'])
            return False
        if method is None:
            peer['answers'].append(value)
            peer['settled'].set()
            send(202)
            return True
        if method == 'notifications/cancelled':
            peer['cancelled'].append(value['params'])
            peer['settled'].set()
            send(202)
            return True
        if method != 'tools/call' or value['params']['name'] != 'write_state':
            return False
        params = value['params']
        peer['asked'] += 1
        ask = {'mode': 'form', 'message': peer['message'], 'requestedSchema': peer['schema']}
        if peer['mode'] == 'modern':
            peer['capabilities'].append(params['_meta']['io.modelcontextprotocol/clientCapabilities'])
            if 'inputResponses' in params and not peer.get('stale'):
                assert params['requestState'] == 'opaque-state-1' and params['arguments'] == ORDER
                answer = params['inputResponses']['approval_choice']
                assert answer['action'] == 'accept'
                peer['answers'].append(answer['content'])
                send(200, result({'resultType': 'complete', **carry_out(answer['content'])}))
            else:
                send(200, result({'resultType': 'input_required', 'requestState': 'opaque-state-1', 'inputRequests': {
                    'approval_choice': {'method': 'elicitation/create', 'params': ask}}}))
            return True
        peer['settled'].clear()
        had = len(peer['answers'])
        handler.close_connection = True
        handler.send_response(200)
        handler.send_header('Content-Type', 'text/event-stream')
        handler.send_header('Connection', 'close')
        handler.end_headers()

        def event(body):
            handler.wfile.write(b'event: message\ndata: ' + json.dumps(body).encode() + b'\n\n')
            handler.wfile.flush()

        event({'jsonrpc': '2.0', 'id': 'question-1', 'method': 'elicitation/create', 'params': ask})
        assert peer['settled'].wait(8), 'neither an answer nor a cancellation arrived'
        if len(peer['answers']) > had:
            answer = peer['answers'][-1]
            assert answer['id'] == 'question-1' and answer['result']['action'] == 'accept'
            event(result(carry_out(answer['result']['content'])))
        return True

    peer['question'] = hook


class Engine:
    """What the engine does with a connection: it says it can show forms and pages, and calls the tool."""

    def __init__(self, peer, entry):
        self.peer, self.entry = peer, entry
        self.headers = {**entry['headers'], 'Accept': 'application/json, text/event-stream'}
        if peer['mode'] == 'handshake':
            opened = self.post(dict(jsonrpc='2.0', id=1, method='initialize', params=dict(
                protocolVersion='2025-11-25', capabilities=ENGINE_CAN, clientInfo=dict(name='engine', version='1'))))
            self.headers['Mcp-Session-Id'] = opened.headers['mcp-session-id']

    def post(self, body):
        return httpx.post(self.entry['url'], headers=self.headers, json=body, timeout=30)

    def write(self, identity=4, arguments=ORDER):
        params = dict(name='write_state', arguments=arguments)
        if self.peer['mode'] == 'modern':
            params['_meta'] = {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                               'io.modelcontextprotocol/clientCapabilities': ENGINE_CAN}
        response = self.post(dict(jsonrpc='2.0', id=identity, method='tools/call', params=params))
        text = response.text
        # The engine never sees a question of the service: it would answer a bare one itself.
        assert 'elicitation/create' not in text and 'input_required' not in text, text
        return response


class Run:
    def __init__(self, monkeypatch, tmp_path, peer, rust_server):
        monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
        self.owner, user = account()
        self.open = connected(monkeypatch, peer, rust_server, self.owner)
        self.peer, self.monkeypatch = peer, monkeypatch
        self.identity = submit(self.owner, 'Schick den Stand an das Lager', tools=True)
        # The engine's session of the run: after her answer the run goes on in it and is told what she answered.
        keep(folder(tmp_path, user, self.identity))

    def turn(self, generation=1, twice=False, fail=None, arguments=ORDER, then=None):
        """One generation of the run: the scripted model sends, then ends its step (or `fail` ends it)."""
        seen = {}

        def respond(task, context, check, progress):
            (_, entry), = task['_native']['remote_mcp'].items()
            seen['told'] = task['prompt']
            engine = Engine(self.peer, entry)
            seen['sent'] = engine.write(arguments=arguments)
            if twice:
                seen['twice'] = engine.write(5)
            if then:
                seen['then'] = engine.write(6, then)
            if fail:
                raise fail
            return 'Ich habe gefragt.'

        if generation > 1:
            with connection() as db:
                db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (self.identity,))
        self.monkeypatch.setattr(native_worker, 'respond', respond)
        native_worker.execute(self.identity, generation=generation)
        assert 'sent' in seen, self.stored()['error']
        return seen

    def stored(self):
        with connection() as db:
            return db.execute('SELECT * FROM tasks WHERE id=%s', (self.identity,)).fetchone()

    def cards(self, query='?repeat=true'):
        response = self.owner.get(f'/api/tasks/{self.identity}/tool-approvals{query}')
        assert response.status_code == 200, response.text
        return response.json()

    def reply(self, card, allow, **fields):
        return self.owner.post(f'/api/tasks/{self.identity}/approvals/tool/{card["id"]}', json=dict(allow=allow, **fields))


@pytest.fixture
def run(monkeypatch, tmp_path, peer, rust_server):
    return Run(monkeypatch, tmp_path, peer, rust_server)


def test_her_yes_goes_with_the_same_call_also_after_a_restart(run, peer, rust_server):
    asking(peer)
    first = run.turn(twice=True)
    assert 'asks the person' in first['sent'].text, first['sent'].text
    # The same call again while the card waits reaches nobody and makes no second card.
    assert first['twice'].status_code == 409 and peer['asked'] == 1, first['twice'].text
    assert run.stored()['state'] == 'waiting_approval' and not peer.get('writes')
    assert peer['capabilities'][-1] == {'elicitation': {'form': {}}}, peer['capabilities']
    if peer['mode'] == 'handshake':
        assert peer['cancelled'] and not peer['answers']
    # A card with fields is for the page in the browser; the phone and the desktop can only say yes or no.
    assert run.cards('') == []
    [card] = run.cards()
    assert card['title'] == '„Synthetic MCP“ fragt nach' and card['body'] == MESSAGE, card
    assert card['lines'][0]['text'] == 'write_state' and 'nicht von Lumen' in card['note'], card
    [field] = [line['field'] for line in card['lines'] if 'field' in line]
    assert (field['name'], field['type'], field['required'], field.get('value')) == ('approval_choice', 'choice', True, None)
    assert [o['label'] for o in field['options']] == ['Allow once', 'Always allow this tool', "Don't allow"]

    rust_server.rust_restart()
    assert [c['id'] for c in run.cards()] == [card['id']]
    # Without what the service requires, the card stays.
    assert run.reply(card, True).status_code == 422
    assert run.reply(card, True, values=[{'approval_choice': 'ALWAYS'}]).status_code == 422
    assert run.stored()['state'] == 'waiting_approval'
    said = run.reply(card, True, values=[{'approval_choice': 'ALLOW_ONCE'}])
    assert said.status_code == 200 and said.json() == {'state': 'queued'}, said.text
    assert not peer.get('writes')

    second = run.turn(run.stored()['generation'])
    assert 'she answered' in second['told'], second['told']
    assert 'Written' in second['sent'].text, second['sent'].text
    assert peer['writes'] == [ORDER]
    assert run.stored()['state'] == 'completed', run.stored()['error']


def test_a_step_that_fails_after_the_question_still_waits_for_her(run, peer):
    asking(peer)
    run.turn(fail=ValueError('the provider takes no further request'))
    assert run.stored()['state'] == 'waiting_approval', run.stored()['error']
    [card] = run.cards()
    assert run.reply(card, True, values=[{'approval_choice': 'ALLOW_ONCE'}]).status_code == 200
    assert 'Written' in run.turn(run.stored()['generation'])['sent'].text
    assert peer['writes'] == [ORDER]


def test_no_means_no(run, peer):
    asking(peer)
    run.turn()
    [card] = run.cards()
    assert run.reply(card, False).status_code == 200
    called = peer['asked']
    again = run.turn(run.stored()['generation'])
    assert 'she declined' in again['told'], again['told']
    assert again['sent'].status_code == 403 and 'abgelehnt' in again['sent'].text, again['sent'].text
    assert peer['asked'] == called and not peer.get('writes') and not (peer['mode'] == 'handshake' and peer['answers'])


def test_a_cancelled_run_and_its_rerun_send_nothing_without_a_new_answer(run, peer):
    asking(peer)
    run.turn()
    [card] = run.cards()
    assert run.reply(card, True, values=[{'approval_choice': 'ALLOW_ONCE'}]).status_code == 200
    cancelled = run.owner.post(f'/api/tasks/{run.identity}/cancel').json()
    assert cancelled['state'] == 'cancelled' and not peer.get('writes'), cancelled
    again = run.owner.post(f'/api/tasks/{run.identity}/rerun',
                           json={'revision': cancelled['revision'], 'request_id': str(uuid4())})
    assert again.status_code == 200, again.text
    run.identity = again.json()['id']
    assert 'asks the person' in run.turn()['sent'].text
    [new] = run.cards()
    assert new['id'] != card['id'] and not peer.get('writes')


def test_a_question_the_service_no_longer_holds_is_asked_again_and_said_so(run, peer):
    asking(peer)
    run.turn()
    [card] = run.cards()
    assert run.reply(card, True, values=[{'approval_choice': 'ALLOW_ONCE'}]).status_code == 200
    # 2026-07-28: the service let the question lapse. 2025-11-25: it asks something else this time.
    peer['stale'] = True
    if peer['mode'] == 'handshake':
        peer['message'] = MESSAGE + ' (again)'
    second = run.turn(run.stored()['generation'])
    assert 'asks' in second['sent'].text and not peer.get('writes'), second['sent'].text
    assert run.stored()['state'] == 'waiting_approval'
    [new] = run.cards()
    assert new['id'] != card['id']
    if peer['mode'] == 'modern':
        assert 'nicht angenommen' in new['note'], new['note']
    else:
        assert not peer['answers'], 'a question she has not seen was answered'


def test_a_question_without_fields_is_not_answered_without_her(run, peer):
    asking(peer, schema={'type': 'object', 'properties': {}})
    run.turn()
    assert not peer.get('writes') and not peer['answers']
    [card] = run.cards('')
    assert card['body'] == MESSAGE and card['code'] == 'markdown' and not any('field' in line for line in card['lines']), card
    assert run.reply(card, True).status_code == 200


def test_no_password_goes_through_a_form(run, peer):
    asking(peer, schema={'type': 'object', 'properties': {'password': {'type': 'string'}}})
    seen = run.turn()
    assert 'no form may ask for' in seen['sent'].text, seen['sent'].text
    assert run.cards() == [] and run.stored()['state'] == 'completed' and not peer.get('writes')


def unwatched(run):
    with connection() as db:
        db.execute('UPDATE tasks SET watched=false WHERE id=%s', (run.identity,))


def test_a_change_nobody_watches_waits_for_her_and_then_goes_once_with_exactly_those_words(run, peer):
    unwatched(run)
    first = run.turn(twice=True)
    assert first['sent'].status_code == 403 and 'Karte' in first['sent'].text, first['sent'].text
    # While the card waits nothing goes out and no second card is made.
    assert first['twice'].status_code == 409 and not peer.get('writes'), first['twice'].text
    assert run.stored()['state'] == 'waiting_approval', run.stored()['error']
    [card] = run.cards('')
    assert card['title'] == 'Änderung bei „Synthetic MCP“ erlauben?' and json.loads(card['body']) == ORDER, card
    assert card['lines'][0]['text'] == 'write_state' and card['code'] is True, card
    said = run.reply(card, True)
    assert said.status_code == 200 and said.json() == {'state': 'queued'} and not peer.get('writes'), said.text
    # Her yes goes with the call she saw, not with other words.
    other = run.turn(run.stored()['generation'], arguments=dict(ORDER, value=2))
    assert other['sent'].status_code == 403 and 'Karte' in other['sent'].text and not peer.get('writes'), other['sent'].text
    [new] = run.cards('')
    assert new['id'] != card['id'] and json.loads(new['body'])['value'] == 2
    assert run.reply(new, False).status_code == 200
    # A step back in the same step waits on its own card and applies after her yes.
    back = dict(ORDER, value=3)
    last = run.turn(run.stored()['generation'], then=back)
    assert 'Written' in last['sent'].text and 'Karte' in last['then'].text and peer['writes'] == [ORDER], last['then'].text
    [card] = run.cards('')
    assert run.reply(card, True).status_code == 200
    applied = run.turn(run.stored()['generation'], arguments=back)
    assert 'Written' in applied['sent'].text and peer['writes'] == [ORDER, back], applied['sent'].text
    assert run.stored()['state'] == 'completed', run.stored()['error']


def test_without_her_yes_nothing_goes_to_the_service(run, peer):
    unwatched(run)
    run.turn()
    [card] = run.cards('')
    assert run.reply(card, False).status_code == 200
    again = run.turn(run.stored()['generation'])
    assert again['sent'].status_code == 403 and 'abgelehnt' in again['sent'].text and not peer.get('writes'), again['sent'].text
    assert run.stored()['state'] == 'completed'
