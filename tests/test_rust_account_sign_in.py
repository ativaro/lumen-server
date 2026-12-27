"""A provider ends a sign-in: told once, not tried again, and carried on after the new sign-in. An outage is waited out."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb
import pytest

from accounts import no_quiet
from database import connection
import native_worker
from test_auth import account
from test_inbox_oauth import APP, APP_REFUSED, ENTERED, provider as provider, without_server_setting
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account, dav_server as dav_server
from test_rust_inbox_oauth import expiring_mailbox, prepare_flow
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_messages import messages
from test_rust_service_origins import administrator


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def rows(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchall()


def value(sql, *args):
    return next(iter(rows(sql, *args)[0].values()))


def run(sql, *args):
    with connection() as db:
        db.execute(sql, args)


def notices():
    return rows("SELECT title,body,resolved,origin FROM notifications WHERE source_key LIKE 'account-sign-in:%%' ORDER BY id")


def pause(account_id):
    return value('SELECT extract(epoch FROM next_due-now()) FROM inbox_sync_state WHERE account_id=%s', account_id)


def test_an_ended_provider_sign_in_is_told_once_and_a_new_one_carries_on(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, person = account()
    no_quiet(person)
    box = expiring_mailbox(owner, native, provider, 'box')
    sync, listing = '/api/inbox/accounts/' + box + '/sync', lambda: native.get('/api/inbox/accounts', headers=auth(owner)).json()[0]
    native.post(sync, headers=auth(owner)).raise_for_status()
    provider['refused'] = (400, {'error': 'invalid_grant'})
    assert native_worker.mail_sync(box) is True
    [notice] = notices()
    assert notice['title'] == 'Dein Microsoft-Postfach braucht eine neue Anmeldung' and '„box“' in notice['body']
    assert notice['origin'] == {'kind': 'inbox_account', 'id': box, 'item_ref': 'mail'}
    assert listing()['sign_in_ended'] and 'Stand ist alt' in listing()['last_error']
    # As the bell shows it and as „Mit Lumen besprechen“ reads it: the place it leads to is kept.
    [shown] = native.get('/api/notifications/feed', headers=auth(owner)).json()['items']
    assert shown['origin'] == notice['origin'] and shown.get('source_current') is not False
    told = native.get('/api/notifications/%d/context' % shown['id'], headers=auth(owner)).json()
    assert told['origin'] == notice['origin'] and notice['title'] in told['prompt']
    assert native.get(sync, headers=auth(owner)).json()['error'].startswith('Die Anmeldung wurde beendet')

    # Nothing asks the provider again: not the sync, however long it waited, and not a read.
    asked = len(provider['calls'])
    run("UPDATE inbox_sync_state SET next_due=now()-interval '2 hours' WHERE account_id=%s", box)
    assert native_worker.mail_due() is False and native_worker.mail_sync(box) is False
    read = native.get('/api/inbox/accounts/' + box + '/folders', headers=auth(owner))
    assert read.status_code == 424 and read.json()['detail'].startswith('Die Anmeldung wurde beendet'), read.text
    assert len(provider['calls']) == asked and len(notices()) == 1

    del provider['refused']
    provider['token_changes'] = {}
    path = prepare_flow(owner, native, provider, 'microsoft', account_id=box)
    native.post(path + '/confirm', headers=auth(owner), json=dict(title='box', store_credentials=True)).raise_for_status()
    assert notices()[0]['resolved'] and 'sign_in_ended' not in listing() and 'last_error' not in listing()
    assert rows('SELECT 1 FROM account_sign_ins') == []
    assert pause(box) <= 0 and native_worker.mail_due() is True


def test_a_provider_that_only_fails_for_now_is_waited_out_in_growing_steps(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, _ = account()
    box = expiring_mailbox(owner, native, provider, 'box')
    native.post('/api/inbox/accounts/' + box + '/sync', headers=auth(owner)).raise_for_status()
    provider['refused'] = (503, {'error': 'temporarily_unavailable'})
    assert native_worker.mail_sync(box) is True
    assert 30 < pause(box) <= 60
    for waited, low, high in (('10 minutes', 590, 610), ('5 hours', 3590, 3600)):
        run('UPDATE account_sign_ins SET failing_since=now()-%s::interval', waited)
        run('UPDATE inbox_sync_state SET next_due=now() WHERE account_id=%s', box)
        assert native_worker.mail_sync(box) is True
        assert low < pause(box) <= high
    assert notices() == [] and value('SELECT ended FROM account_sign_ins') is None


@pytest.mark.parametrize('case,said', [
    ('secret', APP_REFUSED),
    ('another', 'Anbieter-Registrierung geändert. Konto erneut verbinden.'),
    ('removed', 'Die Serververwaltung muss zuerst die Anbieter-Anwendung registrieren.'),
])
def test_what_only_the_administration_can_mend_is_said_at_the_mailbox(request, provider, monkeypatch, case, said):
    """No passing trouble, no ended sign-in, and what is known of a folder stays."""
    without_server_setting(monkeypatch)
    boss, _ = administrator()
    boss.put(APP, json=ENTERED).raise_for_status()
    native = request.getfixturevalue('rust_server')
    owner, person = account()
    box = expiring_mailbox(owner, native, provider, 'box')
    sync = '/api/inbox/accounts/' + box + '/sync'
    native.post(sync, headers=auth(owner)).raise_for_status()
    run("UPDATE inbox_sync_state SET discovered=now(),folders=%s WHERE account_id=%s", Jsonb([{'id': 'INBOX'}]), box)
    run("INSERT INTO inbox_sync_folders(account_id,user_id,folder,validity,uids) VALUES(%s,%s,'INBOX',7,%s)",
        box, person['id'], Jsonb({'2': True}))
    if case == 'secret':
        provider['wrong_secret'] = True
    elif case == 'another':
        boss.put(APP, json={**ENTERED, 'client_id': 'another-application'}).raise_for_status()
    else:
        boss.delete(APP).raise_for_status()
    assert native_worker.mail_sync(box) is True
    assert value('SELECT uids FROM inbox_sync_folders') == {'2': True}
    assert native.get(sync, headers=auth(owner)).json()['error'] == said
    assert notices() == [] and value('SELECT ended FROM account_sign_ins') is None


@pytest.mark.parametrize('imap_server', ['ssl'], indirect=True)
def test_a_refused_password_stops_the_retries_and_loses_no_mail(imap_server, rust_server, monkeypatch, tmp_path):
    messages(imap_server, 3)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    box = cfg['id']
    path = '/api/inbox/accounts/' + box
    status = lambda: rust_server.get(path + '/sync', headers=auth(owner)).json()

    def round_():
        run("UPDATE inbox_sync_state SET next_due=now(),discovered=discovered-interval '10 minutes' WHERE account_id=%s", box)
        for _ in range(9):
            if not native_worker.mail_sync(box) or pause(box) > 30:
                break

    rust_server.post(path + '/sync', headers=auth(owner)).raise_for_status()
    round_()
    assert status()['complete']
    reference = status()['messages'][0]['reference_id']

    # A server that is only busy is not a refusal.
    imap_server['refuse'] = [b'LOGIN']
    round_()
    assert notices() == [] and value('SELECT ended FROM account_sign_ins') is None
    del imap_server['refuse']

    imap_server['reject'] = True
    imap_server['messages'][4] = imap_server['messages'][3].replace(b'3', b'4')
    round_()
    assert [n['title'] for n in notices()] == ['Dein Postfach braucht eine neue Anmeldung']
    tried = imap_server['verbs'].count(b'LOGIN')
    run("UPDATE inbox_sync_state SET next_due=now()-interval '2 hours' WHERE account_id=%s", box)
    assert native_worker.mail_due() is False and native_worker.mail_sync(box) is False
    assert rust_server.get(path + '/folders', headers=auth(owner)).status_code == 424
    assert imap_server['verbs'].count(b'LOGIN') == tried and len(notices()) == 1
    thread = rust_server.get('/api/inbox/messages/' + reference + '/thread', headers=auth(owner))
    assert 'Stand ist alt' in thread.json()['stale'][0]['note'], thread.text

    # The server takes the password again, and the check of the connection is the new sign-in.
    imap_server['reject'] = False
    assert rust_server.post(path + '/check', headers=auth(owner), json={}).json()['imap'] is True
    assert notices()[0]['resolved'] and rows('SELECT 1 FROM account_sign_ins') == []
    round_()
    assert status()['complete'] and not status()['error']
    assert value("SELECT count(*) FROM events WHERE kind='mail.received'") == 1, 'the mail that came meanwhile'
    assert len(notices()) == 1


def test_a_refused_calendar_password_is_told_once_and_a_check_carries_on(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    path = '/api/calendar/accounts/' + saved['id']
    listing = lambda: rust_server.get('/api/calendar/accounts', headers=auth(owner)).json()[0]
    due = lambda: run('UPDATE calendar_accounts SET checked_at=NULL')

    peer['data']['status'] = 503
    due()
    assert native_worker.calendar_sync(saved['id']) is True
    assert notices() == [] and 'sign_in_ended' not in listing()

    peer['data']['status'] = 401
    due()
    assert native_worker.calendar_sync(saved['id']) is True
    assert [n['title'] for n in notices()] == ['Dein Kalender braucht eine neue Anmeldung']
    assert listing()['sign_in_ended'] and listing()['connection_error'].startswith('Die Anmeldung wurde beendet')
    asked = len(peer['data']['requests'])
    due()
    assert native_worker.calendar_sync(saved['id']) is False and len(peer['data']['requests']) == asked

    del peer['data']['status']
    assert rust_server.post(path + '/check', headers=auth(owner), json={}).json()['connected'] is True
    assert notices()[0]['resolved'] and 'sign_in_ended' not in listing() and len(notices()) == 1


def waiting_mail(owner, native, box, subject):
    """A mail approved for an hour from now."""
    body = dict(id=str(uuid4()), account_id=box, recipients=['to@example.test'], subject=subject, body='Hello')
    made = native.post('/api/inbox/drafts', headers=auth(owner), json=body)
    made.raise_for_status()
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    native.post('/api/inbox/drafts/%s/approve' % body['id'], headers=auth(owner),
                json=dict(revision=made.json()['revision'], send_at=later)).raise_for_status()
    return body['id']


def draft(identity):
    [row] = rows("""SELECT d.state,d.detail,d.scheduled_at,d.approved_revision=d.revision AS approved,
                 d.account_revision=a.revision AS current FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id
                 WHERE d.id=%s""", identity)
    return row


def test_what_was_approved_stays_approved_after_the_new_sign_in(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, _ = account()
    box = expiring_mailbox(owner, native, provider, 'box')
    stale = waiting_mail(owner, native, box, 'approved before the account changed')
    native.patch('/api/inbox/accounts/%s/settings' % box, headers=auth(owner),
                 json=dict(revision=1, title='box')).raise_for_status()
    planned, untried, tried = (waiting_mail(owner, native, box, name) for name in ('later', 'untried', 'tried'))
    when = draft(planned)['scheduled_at']
    native.post('/api/inbox/accounts/' + box + '/sync', headers=auth(owner)).raise_for_status()
    provider['refused'] = (400, {'error': 'invalid_grant'})
    assert native_worker.mail_sync(box) is True
    # Two come due while the sign-in is ended: the worker tries the one and has not yet come to the other.
    run("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", tried)
    native_worker.step('inbox')
    assert draft(tried)['state'] == 'pending' and draft(tried)['detail'].endswith('Es wurde nichts versendet.')
    run("UPDATE mail_drafts SET scheduled_at=now()-interval '1 hour' WHERE id=%s", untried)

    del provider['refused']
    provider['token_changes'] = {}
    path = prepare_flow(owner, native, provider, 'microsoft', account_id=box)
    native.post(path + '/confirm', headers=auth(owner), json=dict(title='box', store_credentials=True)).raise_for_status()
    assert draft(planned) == dict(state='scheduled', detail='', scheduled_at=when, approved=True, current=True)
    assert [draft(identity)['state'] for identity in (stale, untried, tried)] == ['pending'] * 3


def test_open_event_proposals_stay_open_after_the_new_calendar_sign_in(request, provider):
    native = request.getfixturevalue('rust_server')
    owner, user = account()
    confirm = dict(title='Calendar', store_credentials=True)
    path = prepare_flow(owner, native, provider, 'microsoft', purpose='calendar')
    calendar = native.post(path + '/confirm', headers=auth(owner), json=confirm).json()['id']
    current, stale = str(uuid4()), str(uuid4())
    for identity, revision in ((current, 1), (stale, 0)):
        run("""INSERT INTO calendar_proposals(id,user_id,data_owner,account_id,request_hash,payload)
            VALUES(%s,%s,ROW(%s,NULL)::lumen_data_owner,%s,'x',%s)""",
            identity, user['id'], user['id'], calendar, Jsonb(dict(account_revision=revision)))
    again = prepare_flow(owner, native, provider, 'microsoft', purpose='calendar', calendar_id=calendar)
    native.post(again + '/confirm', headers=auth(owner), json=confirm).raise_for_status()
    found = {str(r['id']): (r['state'], r['revision']) for r in rows(
        "SELECT id,state,(payload->>'account_revision')::int AS revision FROM calendar_proposals")}
    assert found == {current: ('pending', 2), stale: ('declined', 0)}
