"""A connected service asks the person in the middle of an app's call (`rust/src/service_questions.rs`): her click gets the
card at once, background work waits and tells her, and in both only the same call made again takes her answer along. The
service is the asking TLS peer of `test_rust_mcp_questions`, both protocol versions; no provider is reached.

`lumen-backend service-call` (debug builds only) does an app's work in a process of its own; no app asks yet."""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

import native_worker
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_questions import CHOICE, MESSAGE, ORDER, asking
from test_rust_mcp_watch import peer as peer
from test_rust_service_client import connected


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


WRITE = dict(tool='write_state', arguments=ORDER)
YES = dict(allow=True, values=[dict(approval_choice='ALLOW_ONCE')])
NO = dict(allow=False)


class App:
    """One app of one person and her connection to the asking service."""

    def __init__(self, peer, server):
        self.owner, self.user, service = connected(peer)
        self.peer, self.server, self.service = peer, server, service['id']

    def call(self, work=None, **changed):
        """One piece of the app's work that makes the call: her click, or background work under its name."""
        request = dict(user=str(self.user['id']), service=self.service, calls=[WRITE | changed])
        if work:
            request['work'] = work
        done = subprocess.run([str(native_worker.binary()), 'service-call'], input=json.dumps(request).encode(),
                              capture_output=True, env=self.server.rust_env, check=True, timeout=120)
        [result] = json.loads(done.stdout)['results']
        return result

    def card(self, question, owner=None):
        return self.server.get('/api/service-questions/' + question['id'], headers=auth(owner or self.owner))

    def answer(self, question, body, owner=None):
        return self.server.post('/api/service-questions/' + question['id'], headers=auth(owner or self.owner), json=body)

    def writes(self):
        return self.peer.get('writes', [])


def rows(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchall()


def notices():
    return rows("SELECT id,title,body,kind,attention,resolved,origin FROM notifications WHERE source_key LIKE 'service-question:%%' ORDER BY id")


def due(work):
    """What an app's loop asks before it takes up its work again, as the module says it."""
    return not rows("SELECT 1 FROM service_questions q WHERE q.work=%s AND q.state='open' AND q.expires>now()", work)


def asked_card(result):
    assert result['status'] == 428 and result['unclear'] is False, result
    return result['question']


@pytest.fixture
def app(peer, rust_server):
    asking(peer)
    return App(peer, rust_server)


def test_a_click_gets_the_card_at_once_and_her_answer_finishes_it(app, peer):
    first = app.call()
    card = asked_card(first)
    assert card['title'] == '„Synthetic“ fragt nach' and card['body'] == MESSAGE and card['code'] == 'markdown'
    assert card['lines'][0] == dict(label='Aufruf', text='write_state') and dict(label='to', text=ORDER['to']) in card['lines']
    [field] = [line['field'] for line in card['lines'] if 'field' in line]
    assert field['options'][2] == dict(value='DENY_ONCE', label="Don't allow")
    # Neither what the service keeps for itself nor the words of a run go to the page.
    assert set(card) == {'id', 'title', 'body', 'lines', 'note', 'code'}
    assert 'opaque-state-1' not in json.dumps(rows('SELECT card FROM service_questions'), default=str)
    assert app.writes() == [] and peer['capabilities'][0] == {'elicitation': {'form': {}}}
    assert notices() == []

    assert app.card(card).json() == card
    stranger, _ = account()
    assert app.card(card, stranger).status_code == 409 and app.answer(card, YES, stranger).status_code == 409
    # A second click shows the same card; the service is not asked again.
    assert asked_card(app.call())['id'] == card['id'] and peer['asked'] == 1
    assert app.answer(card, dict(allow=True, values=[dict(approval_choice='SOMETHING')])).status_code == 422

    # A second click on „Antwort senden“ finds nothing to answer, and one answer makes one call.
    assert app.answer(card, YES).json() == dict(state='answered')
    assert app.answer(card, YES).status_code == 409 and app.card(card).status_code == 409
    assert app.writes() == []
    assert app.call() == dict(text='Written', data=None)
    assert app.writes() == [ORDER] and peer['asked'] == 2
    assert rows('SELECT 1 FROM service_questions') == []
    # Her answer was for that one call: the next one is asked again.
    assert asked_card(app.call())['id'] != card['id'] and app.writes() == [ORDER]


def test_her_answer_goes_only_with_the_very_same_call(app, peer):
    card = asked_card(app.call())
    app.answer(card, YES).raise_for_status()
    other = app.call(arguments=ORDER | dict(value=2))
    assert asked_card(other)['id'] != card['id'] and app.writes() == []
    assert app.call() == dict(text='Written', data=None)
    assert app.writes() == [ORDER]


def test_background_work_waits_for_her_and_tells_her(app, peer):
    card = asked_card(app.call(work='mail:1'))
    [notice] = notices()
    assert notice['title'] == '„Synthetic“ fragt nach' and notice['body'].startswith('Lumen wartet auf deine Antwort')
    assert notice['kind'] == 'decision' and notice['attention'] and not notice['resolved']
    assert notice['origin'] == dict(kind='service_question', id=card['id'])
    [shown] = app.server.get('/api/notifications/feed', headers=auth(app.owner)).json()['items']
    assert shown['origin'] == notice['origin'] and shown.get('source_current') is not False
    # The work stays as it is: the app leaves it alone, and a try that comes all the same sends nothing.
    assert not due('mail:1') and asked_card(app.call(work='mail:1'))['id'] == card['id']
    assert peer['asked'] == 1 and len(notices()) == 1 and app.writes() == []
    # Her click on the same call is another matter and does not take the work's question.
    assert asked_card(app.call())['id'] != card['id']

    app.answer(card, YES).raise_for_status()
    assert notices()[0]['resolved'] and due('mail:1')
    assert app.call(work='mail:1') == dict(text='Written', data=None)
    assert app.writes() == [ORDER]


def test_not_now_carries_nothing_out(app, peer):
    card = asked_card(app.call())
    assert app.answer(card, NO).json() == dict(state='declined')
    assert rows('SELECT 1 FROM service_questions') == []
    # A click is simply over; the next one is asked anew.
    assert asked_card(app.call())['id'] != card['id']

    work = asked_card(app.call(work='mail:2'))
    asked = peer['asked']
    app.answer(work, NO).raise_for_status()
    assert notices()[0]['resolved'] and due('mail:2')
    told = app.call(work='mail:2')
    assert told['status'] == 403 and told['unclear'] is False and 'abgelehnt' in told['detail'], told
    assert peer['asked'] == asked and app.writes() == []


def test_a_question_nobody_answered_in_time_carries_nothing_out(app, peer):
    click = asked_card(app.call())
    work = asked_card(app.call(work='mail:3'))
    [(days,)] = [tuple(row.values()) for row in rows('SELECT round(extract(epoch FROM max(expires)-now())/86400) FROM service_questions')]
    assert days == 7
    with connection() as db:
        db.execute("UPDATE service_questions SET expires=now()-interval '1 second'")
    assert app.answer(click, YES).status_code == 409 and app.answer(work, YES).status_code == 409
    assert due('mail:3')
    asked = peer['asked']
    late = app.call(work='mail:3')
    assert late['status'] == 410 and late['unclear'] is False and 'rechtzeitig' in late['detail'], late
    assert peer['asked'] == asked and notices()[0]['resolved']
    assert asked_card(app.call())['id'] != click['id'] and app.writes() == []

    # Work that was changed or withdrawn never comes back: the next question clears its old Mitteilung away.
    old = asked_card(app.call(work='mail:6'))
    with connection() as db:
        db.execute("UPDATE service_questions SET expires=now()-interval '2 days' WHERE work='mail:6'")
    asked_card(app.call(work='mail:7'))
    assert [n['resolved'] for n in notices() if n['origin']['id'] == old['id']] == [True], notices()


def test_two_tries_after_her_yes_make_one_call(app, peer):
    if peer['mode'] != 'modern':
        pytest.skip('the asking peer keeps one stream at a time')
    card = asked_card(app.call(work='mail:4'))
    app.answer(card, YES).raise_for_status()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: app.call(work='mail:4'), range(2)))
    assert app.writes() == [ORDER], results
    assert [result.get('text') for result in results].count('Written') == 1, results


def test_a_question_the_service_no_longer_holds_is_asked_again_and_said_so(app, peer):
    card = asked_card(app.call())
    app.answer(card, YES).raise_for_status()
    # 2026-07-28: it asks once more. 2025-11-25: other words, so her answer is not for them.
    peer['stale'], peer['message'] = True, MESSAGE if peer['mode'] == 'modern' else MESSAGE + ' (neu)'
    again = asked_card(app.call())
    assert again['id'] != card['id'] and app.writes() == []
    assert ('noch einmal' in again['note']) is (peer['mode'] == 'modern')


def test_no_password_goes_through_a_form(app, peer):
    peer['schema'] = dict(type='object', properties=dict(password=dict(type='string')))
    refused = app.call(work='mail:5')
    assert refused['status'] == 422 and refused['unclear'] is False and 'nicht zeigen kann' in refused['detail'], refused
    assert 'question' not in refused and notices() == [] and rows('SELECT 1 FROM service_questions') == []
    assert app.writes() == [] and CHOICE['required'] == ['approval_choice']
