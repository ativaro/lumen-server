"""Google's old sign-in is gone: what hung on it rests with its stored rows untouched, the person is told once, and what
she had released is a draft again."""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from database import connection
import native_worker
from code_clock import tick
from code_plans import node, plan
from service_keys import service_cipher, service_config as credentials
from test_code_triggers_v3 import due, enable, test_saved
from test_rust_mail_body import mixed
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_folders import imap_server as imap_server, mailbox

MOVED = 'Google wird jetzt anders verbunden'


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def rows(sql, *args):
    with connection() as db:
        return db.execute(sql, args).fetchall()


def run(sql, *args):
    with connection() as db:
        db.execute(sql, args)


def to_google(box):
    """An account as the former Google sign-in left it."""
    [row] = rows('SELECT * FROM mail_accounts WHERE id=%s', box)
    config = json.dumps(credentials(row) | dict(auth_provider='google')).encode()
    run("UPDATE mail_accounts SET auth_provider='google',config_cipher=%s WHERE id=%s",
        service_cipher().encrypt(config).decode(), box)


def stored(box):
    return (rows('SELECT * FROM mail_accounts WHERE id=%s', box),
            rows('SELECT * FROM inbox_oauth_tokens WHERE account_id=%s', box))


def told():
    return rows("SELECT title,body,read,origin FROM notifications WHERE source_key='account-sign-in:google-moved'")


@pytest.mark.parametrize('imap_server', ['ssl'], indirect=True)
def test_an_old_google_mailbox_rests_and_she_is_told_once(imap_server, rust_server, monkeypatch, tmp_path):
    native = rust_server
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    box = cfg['id']
    path = '/api/inbox/accounts/' + box
    native.post(path + '/sync', headers=auth(owner)).raise_for_status()
    drafts = {}
    later = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    for subject, when in (('Due now', {}), ('Next week', dict(send_at=later))):
        body = dict(id=str(uuid4()), account_id=box, recipients=['to@example.test'], subject=subject, body='x')
        owner.post('/api/inbox/drafts', json=body).raise_for_status()
        native.post('/api/inbox/drafts/' + body['id'] + '/approve', headers=auth(owner),
                    json=dict(revision=1) | when).raise_for_status()
        drafts[subject] = body['id']
    to_google(box)
    run("INSERT INTO inbox_oauth_tokens(account_id,user_id,config_cipher) VALUES(%s,%s,'kept')", box, user['id'])
    run("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", drafts['Due now'])
    before, spoken = stored(box), len(imap_server['verbs'])

    for _ in range(3):
        native_worker.housekeeping()
        native_worker.step('inbox')
    [notice] = told()
    assert notice['title'] == MOVED and not notice['read']
    for part in (rows('SELECT title FROM mail_accounts WHERE id=%s', box)[0]['title'], 'Due now', 'Next week', 'Regeln und Routinen'):
        assert part in notice['body'], notice['body']
    assert notice['origin'] == dict(kind='inbox_account', id=box, item_ref='mail')
    for draft in drafts.values():
        [row] = rows('SELECT state,scheduled_at,approved_revision,detail FROM mail_drafts WHERE id=%s', draft)
        assert row['state'] == 'pending' and row['scheduled_at'] is None and row['approved_revision'] is None
        assert row['detail'].startswith(MOVED)
    assert rows("SELECT 1 FROM notifications WHERE title='Mailversand bitte prüfen'") == []
    run('UPDATE notifications SET read=true')
    events = lambda: rows("SELECT count(*) n FROM events WHERE kind='inbox.changed'")[0]['n']
    quiet = events()
    native_worker.housekeeping()
    assert [n['read'] for n in told()] == [True] and events() == quiet

    # Nothing asks Google, from the clock or from her.
    assert native_worker.mail_due() is False and native_worker.mail_sync(box) is False
    listed = native.get('/api/inbox/accounts', headers=auth(owner)).json()[0]
    assert listed['sign_in_ended'] is True
    assert native.get(path + '/sync', headers=auth(owner)).json()['error'].startswith(MOVED)
    new = dict(id=str(uuid4()), account_id=box, recipients=['to@example.test'], subject='New', body='x')
    for reply in (native.get(path + '/folders', headers=auth(owner)),
                  native.post(path + '/check', headers=auth(owner)),
                  native.post('/api/inbox/drafts/' + drafts['Due now'] + '/approve', headers=auth(owner),
                              json=dict(revision=rows('SELECT revision FROM mail_drafts WHERE id=%s',
                                                      drafts['Due now'])[0]['revision'])),
                  owner.post('/api/inbox/drafts', json=new)):
        assert reply.status_code == 424 and reply.json()['detail'].startswith(MOVED), reply.text
    assert len(imap_server['verbs']) == spoken
    # The way back to the version before: every stored row of the account is as it was.
    assert stored(box) == before and rows('SELECT 1 FROM account_sign_ins') == []


@pytest.mark.parametrize('imap_server', ['ssl'], indirect=True)
def test_a_rule_on_an_old_google_mailbox_stays_on(imap_server, rust_server, monkeypatch, tmp_path):
    mixed(imap_server)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    source = dict(kind='message', text='', trigger=dict(kind='message', account_id=cfg['id'], mailbox='INBOX',
                                                       sender='', sample=dict(uid=1, validity='7')))
    rule = owner.post('/api/inbox/rules', json=dict(id=str(uuid4()), name='Mail rule',
                                                    plan=plan(source, node('notify')))).json()
    test_saved(owner, rule)
    assert enable(owner, rule).status_code == 200
    to_google(cfg['id'])
    spoken, now = len(imap_server['verbs']), datetime.now(timezone.utc)
    due(rule, now)
    tick(now + timedelta(seconds=1))
    [kept] = rows('SELECT enabled,next_run FROM code_block_triggers WHERE entry_id=%s', rule['id'])
    assert kept['enabled'] and kept['next_run'] > now + timedelta(minutes=30), kept
    assert len(imap_server['verbs']) == spoken
