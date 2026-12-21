"""Lumen Chat on the person's own devices (rights `chat`, migrations 330 and 331): a paired phone and a Lumen Chat
window of her desktop. Membership stays the only right to a chat and its meetings; the device needs `chat` on top."""
import hashlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_auth import account
from test_chat import CHATS, group, listed, ok, person, send, show
from test_chat_links import folder, links, note, post, ref
from test_chat_meetings import delivery, livekit as livekit, mitteilung
from test_chat_lumen import asks_alone, claimed, decide, heard, parked, turns, waiting
from test_chat_lumen import refused as tool_refused
from test_desktop_app_scopes import app_client
from test_desktop_app_session import ISSUE, paired
from test_desktop_seat import seat
from test_mobile_scopes import mobile_storage as mobile_storage, paired_mobile
from test_rust_api import auth, rust_server as rust_server
from test_rust_events import read_frame

pytestmark = pytest.mark.usefixtures('isolated_database')
MIGRATION = Path(__file__).resolve().parents[1] / 'server/migrations/331_chat_right_for_paired_devices.sql'


def named(user, name, client):
    with connection() as db:
        db.execute("UPDATE users SET name=%s WHERE id=%s", (name, user['id']))
    return SimpleNamespace(client=client, id=str(user['id']), name=name, account=user)


def rights(owner, device, areas):
    path = '/api/devices/' + device + '/data-access'
    saved = owner.put(path, json={'areas': areas, 'revision': owner.get(path).json()['revision']})
    assert saved.status_code == 200, saved.text


def phone_of(name):
    owner, user, mobile, identity = paired_mobile()
    return named(user, name, mobile), named(user, name, owner), identity


def desktop_of(name, areas=('chat',)):
    owner, user, device, native = paired()
    rights(owner, device['id'], list(areas))
    return owner, user, device, native, named(user, name, owner)


def refused(client, chat, message):
    for response in (client.get(CHATS), client.get(f'{CHATS}/{chat}'), client.get(CHATS + '/people'),
                     client.get(CHATS + '/things'), client.get(f'{CHATS}/{chat}/messages/{message}/file'),
                     client.post(f'{CHATS}/{chat}/messages', json=dict(text='x', key=str(uuid.uuid4()))),
                     client.post(f'{CHATS}/{chat}/read', json=dict(seq=1))):
        assert response.status_code == 403, f'{response.request.url} {response.status_code} {response.text}'


def test_a_phone_with_the_right_chats_and_without_it_not_at_all():
    phone, anna, identity = phone_of('Anna')
    ben = person('Ben')
    chat = group(anna, ben)
    # A newly paired phone has the right like every other area.
    assert 'chat' in phone.client.get('/api/me').json()['user']['capabilities']
    catalogue = ok(phone.client.get('/api/mobile/catalog', params=dict(client=3)))
    assert 'chat' in catalogue['apps'] and catalogue['supported_apps'][-1] == 'chat'
    assert 'chat' not in ok(phone.client.get('/api/mobile/catalog', params=dict(client=2)))['supported_apps']

    seq = ok(send(phone, chat, 'Vom Handy'))['seq']
    message = show(phone, chat)['messages'][-1]
    assert message['text'] == 'Vom Handy' and chat in listed(phone)
    ok(phone.client.post(f'{CHATS}/{chat}/read', json=dict(seq=seq)))
    ok(phone.client.post(f'{CHATS}/{chat}/messages/{message["id"]}/reactions', json=dict(sign='👍', on=True)))
    ok(phone.client.get(CHATS + '/people'))
    ok(phone.client.get(CHATS + '/things'))

    # A message is found by its id and by its number, as a notice names it; a number that names none still opens.
    for _ in range(3):
        ok(send(ben, chat, 'weiter'))
    for place in (dict(around=message['id']), dict(at=seq)):
        assert message['id'] in [row['id'] for row in show(phone, chat, **place)['messages']]
    assert show(phone, chat, at=10**18)['messages'][-1]['text'] == 'weiter'

    rights(anna.client, identity, ['notes', 'tasks', 'drive'])
    refused(phone.client, chat, message['id'])
    assert 'chat' not in ok(phone.client.get('/api/mobile/catalog', params=dict(client=3)))['apps']


def test_a_phone_is_offered_only_the_things_its_rights_open():
    phone, anna, identity = phone_of('Anna')
    ok(anna.client.post('/api/documents', json={'title': 'Nur mit Notizrecht', 'body': 'x'}))
    assert 'Nur mit Notizrecht' in ok(phone.client.get(CHATS + '/things'))['items'].__repr__()
    rights(anna.client, identity, ['chat'])
    assert ok(phone.client.get(CHATS + '/things'))['items'] == []


def test_a_lumen_chat_window_of_the_desktop_and_no_other_way_in():
    owner, user, device, native, anna = desktop_of('Anna', ['chat', 'notes'])
    ben = person('Ben')
    chat = group(anna, ben)
    window = app_client(native, user, device, 'chat')
    profile = window.get('/api/me').json()['user']
    assert profile['capabilities'] == ['chat'] and profile['desktop_app'] == 'chat'
    here = SimpleNamespace(client=window, id=anna.id, name='Anna')
    ok(send(here, chat, 'Vom Rechner'))
    message = show(here, chat)['messages'][-1]
    assert message['text'] == 'Vom Rechner' and chat in listed(here)
    assert ok(window.get(CHATS + '/things'))['items'] == []

    # Another app's window, and the device token itself, are no way into chats.
    notes = app_client(native, user, device, 'notes')
    refused(notes, chat, message['id'])
    for response in (native.get(CHATS), native.get(f'{CHATS}/{chat}')):
        assert response.status_code in (401, 403), response.text

    # Without the right there is no window.
    rights(owner, device['id'], ['notes'])
    assert window.get(CHATS).status_code == 403
    assert native.post(ISSUE, json={'app': 'chat', 'challenge': 'a' * 64}).status_code == 403


def test_the_devices_hear_that_a_chat_changed(rust_server):
    phone, anna, _ = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl')
    ben = person('Ben')
    chat = group(anna, ben, carl)
    window = app_client(native, user, device, 'chat')
    for who, path in ((phone.client, '/api/mobile/events/stream'), (window, '/api/desktop/events/stream')):
        with connection() as db:
            after = db.execute('SELECT coalesce(max(id),0) AS id FROM events').fetchone()['id']
        ok(send(ben, chat, 'Neu'))
        with rust_server.stream('GET', path, headers=auth(who), params={'after': after}) as response:
            assert response.status_code == 200
            lines = response.iter_lines()
            assert 'chat' in json.loads(read_frame(lines).split('data: ', 1)[1].splitlines()[0])['areas']
            while True:
                frame = read_frame(lines)
                if '"chat.changed"' in frame:
                    break
            data = json.loads(frame.split('data: ', 1)[1].splitlines()[0])
            assert data['area'] == 'chat' and data['resource_id'] == chat


def test_migration_331_gives_the_right_to_devices_that_already_talk_to_lumen():
    def desktop(owner, capabilities):
        return ok(owner.post('/api/devices', json=dict(name='d', capabilities=capabilities)))['id']

    owner, user = account()
    talks, photos, revoked = desktop(owner, ['tasks', 'notes']), desktop(owner, ['photos']), desktop(owner, ['tasks'])
    ok(owner.delete('/api/devices/' + revoked))
    phone, anna, identity = phone_of('Anna')
    rights(anna.client, identity, ['tasks', 'notes'])
    small, _, little = phone_of('Ben')
    rights(_.client, little, ['photos'])
    assert phone.client.get(CHATS).status_code == 403

    def state():
        with connection() as db:
            return {str(row['id']): (row['capabilities'], row['permissions_revision'])
                    for row in db.execute('SELECT id,capabilities,permissions_revision FROM devices').fetchall()}

    before = state()
    for _round in range(2):
        with connection() as db:
            db.execute(MIGRATION.read_text())
    after = state()
    for device in (talks, identity):
        assert after[device] == (before[device][0] + ['chat'], before[device][1]), device
    for device in (photos, revoked, little):
        assert after[device] == before[device], device
    # The session the phone already had chats at once: no new pairing and no new sign-in.
    ok(phone.client.get(CHATS))
    assert 'chat' in phone.client.get('/api/me').json()['user']['capabilities']
    assert small.client.get(CHATS).status_code == 403


@pytest.fixture
def uploads(mobile_storage, monkeypatch):
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_BYTES", "0")
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_PERCENT", "0")
    with connection() as db:
        db.execute("UPDATE storage_targets SET budget_bytes=%s WHERE id='local-data'", (128 * 1024**2,))


def begin(client, name, **more):
    return client.post(f"/api/drive/uploads/{uuid.uuid4()}",
                       json=dict(name=name, size=1, sha256=hashlib.sha256(b"x").hexdigest(), mime="text/plain", **more))


def attach(who, chat, name):
    started = begin(who.client, name)
    assert started.status_code == 200, started.text
    path = f"/api/drive/uploads/{started.json()['id']}"
    ok(who.client.put(path, params=dict(offset=0), content=b"x"))
    saved = ok(who.client.post(path + "/finish"))["id"]
    ok(who.client.post(f"{CHATS}/{chat}/messages", json=dict(text="", file=saved, key=str(uuid.uuid4()))))
    message = show(who, chat)["messages"][-1]
    loaded = who.client.get(f"{CHATS}/{chat}/messages/{message['id']}/file")
    assert loaded.status_code == 200 and loaded.content == b"x", loaded.text
    return saved


def test_the_right_chat_carries_an_attachment_and_nothing_else_into_drive(uploads):
    phone, anna, identity = phone_of('Anna')
    ben = person('Ben')
    chat = group(anna, ben)
    rights(anna.client, identity, ['chat'])
    saved = attach(phone, chat, 'vom-handy.txt')

    # Waiting and calling off; a second begin reconciles the stages and must leave the first one.
    pending = ok(begin(phone.client, 'halb.txt'))['id']
    other = ok(begin(phone.client, 'zweite.txt'))['id']
    assert ok(phone.client.get(f'/api/drive/uploads/{pending}'))['offset'] == 0
    ok(phone.client.delete(f'/api/drive/uploads/{other}'))

    # Only a new file at the top of her own Drive: no folder, no new version, no listing.
    folder = anna.client.post('/api/file-folders', json=dict(name='Akten', parent_id=None))
    folder.raise_for_status()
    assert begin(phone.client, 'a.txt', folder=folder.json()['id']).status_code == 403
    assert begin(phone.client, 'vom-handy.txt', replaces=saved, revision=1).status_code == 403
    assert phone.client.get('/api/files').status_code == 403

    # Without the right, nothing is taken, and a transfer in progress stops.
    rights(anna.client, identity, ['notes'])
    assert begin(phone.client, 'b.txt').status_code == 403
    assert phone.client.put(f'/api/drive/uploads/{pending}', params=dict(offset=0), content=b'x').status_code == 403


def test_the_desktop_chat_window_attaches_too(uploads):
    owner, user, device, native, anna = desktop_of('Anna', ['chat', 'notes'])
    ben = person('Ben')
    chat = group(anna, ben)
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'), id=anna.id, name='Anna')
    attach(window, chat, 'vom-rechner.txt')
    pending = ok(begin(window.client, 'halb.txt'))['id']
    ok(window.client.delete(f'/api/drive/uploads/{pending}'))
    folder = owner.post('/api/file-folders', json=dict(name='Akten', parent_id=None))
    folder.raise_for_status()
    assert begin(window.client, 'a.txt', folder=folder.json()['id']).status_code == 403
    assert begin(app_client(native, user, device, 'notes'), 'b.txt').status_code == 403


def test_a_device_with_the_right_searches_chats_only_and_finds_a_thing_in_them():
    phone, anna, identity = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'notes'])
    ben = person('Ben')
    chat = group(anna, ben, carl)
    ok(send(ben, chat, 'Quittengelee im Keller'))
    note = ok(anna.client.post('/api/documents', json={'title': 'Quittengelee', 'body': 'x'}))['id']
    window = app_client(native, user, device, 'chat')
    for client in (phone.client, window):
        for params in (dict(q='Quittengelee'), dict(q='Quittengelee', app='chat,file,note')):
            groups = ok(client.get('/api/search', params=params))['groups']
            assert [(row['app'], len(row['hits'])) for row in groups] == [('chat', 1)], groups
    # The block "In Chat" next to a thing on the phone.
    assert ok(phone.client.get(CHATS + '/linked', params=dict(kind='note', id=note)))['places'] == []

    assert app_client(native, user, device, 'notes').get('/api/search', params=dict(q='Quitten')).status_code == 403
    rights(anna.client, identity, ['notes'])
    assert phone.client.get('/api/search', params=dict(q='Quittengelee')).status_code == 403
    assert phone.client.get(CHATS + '/linked', params=dict(kind='note', id=note)).status_code == 403


def test_lumen_asked_from_a_device_reads_and_proposes_with_the_right_chat():
    phone, anna, identity = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'tasks'])
    ben = person('Ben')
    chat = group(anna, ben, carl)
    ok(send(ben, chat, 'Abfahrt um neun'))
    window = app_client(native, user, device, 'chat')
    for who, bound in ((phone, identity), (SimpleNamespace(client=window, id=carl.id), device['id'])):
        ok(asks_alone(who, chat, 'Wann geht es los?'))
        task = turns(who)[-1]
        assert str(task['tool_device_id']) == bound
        task = claimed(task['id'])
        assert 'Abfahrt um neun' in heard(task, chat=chat)
        tool_dispatch.invoke(task, 'lumen_chat_write', dict(chat=chat, text='Um neun'))
        assert show(who, chat)['messages'][-1]['text'] == 'Abfahrt um neun', 'sending waits for her yes'

    # Without the right the run reaches no chat, from the phone or the desktop.
    for who, owner_client, bound in ((phone, anna.client, identity), (carl, owner, device['id'])):
        task = claimed(turns(who)[-1]['id'])
        rights(owner_client, bound, ['tasks'])
        assert tool_refused(task, 'lumen_chat_read', dict(chat=chat))
    assert asks_alone(phone, chat, 'Noch da?').status_code == 403
    assert asks_alone(SimpleNamespace(client=window), chat, 'Noch da?').status_code == 403


def test_the_desktop_hears_how_a_chat_notice_goes_and_that_it_is_new_again():
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'notifications'])
    ben = person('Ben')
    anna = person('Anna')
    direct = ok(ben.client.post(CHATS, json=dict(person=carl.id)))['id']
    room = group(anna, ben, carl)

    def notices(after=0):
        return [row for row in ok(native.get('/bridge/notifications', params=dict(after=after)))['items']
                if row['origin'].get('kind') == 'chat']

    ok(send(ben, direct, 'Eins'))
    ok(send(anna, room, 'An alle'))
    first, chatter = notices()
    assert (first['push_mode'], chatter['push_mode']) == ('immediate', 'inbox')
    newest = chatter['id']
    assert notices(newest) == []
    # The second message renews the one notice of that chat: the number stays, the question after it sees it.
    seq = ok(send(ben, direct, 'Zwei'))['seq']
    again, = notices(newest)
    assert (again['id'], again['origin']['item_ref'], again['push_mode']) == (first['id'], str(seq), 'immediate')
    assert again['updated'] > first['updated']
    # Read here, it is nothing new any more.
    ok(native.post(f"/bridge/notifications/{again['id']}", json=dict(revision=again['state_revision'], read=True)))
    assert notices(newest) == []


def states_window(step):
    """Whether the plan of this receipt says that the chat window of a device may show and answer it (`window`)."""
    with connection() as db:
        return db.execute("SELECT confirmation->'window' AS window FROM assistant_tool_calls WHERE id=%s", (step,)).fetchone()['window']


def proposes(who, chat, words):
    """A run asked from this window that wants to send `words` for her; it waits for her yes."""
    ok(asks_alone(who, chat, 'Sag den anderen Bescheid'))
    task = claimed(turns(who)[-1]['id'])
    tool_dispatch.invoke(task, 'lumen_chat_write', dict(chat=chat, text=words))
    parked(task)
    return task


def test_the_chat_window_of_the_desktop_answers_chat_steps_with_her_key_and_nothing_else():
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'tasks'])
    ben = person('Ben')
    chat = group(carl, ben)
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'), id=carl.id, name='Carl')

    task = proposes(window, chat, 'Komme später')
    step, = waiting(window, task)
    assert (step['body'], step['chat']) == ('Komme später', chat)
    assert states_window(step['id']) is True  # the plan says it, no list of tools or of keys does
    # The device token alone issued this window: her yes needs her key, as for every yes over a desktop.
    assert decide(window, task, step['id'], True).status_code == 403
    seat(device['id'])
    ok(decide(window, task, step['id'], True))
    assert show(window, chat)['messages'][-1]['text'] == 'Komme später'

    task = proposes(window, chat, 'Doch nicht')
    ok(decide(window, task, waiting(window, task)[0]['id'], False))
    assert show(window, chat)['messages'][-1]['text'] == 'Komme später'

    # Marking messages is a chat step like sending one, and the window takes its mark back.
    seq = ok(send(ben, chat, 'Zement ist bestellt'))['seq']
    ok(asks_alone(window, chat, 'Markier das'))
    task = claimed(turns(window)[-1]['id'])
    tool_dispatch.invoke(task, 'lumen_chat_write', dict(chat=chat, mark=dict(label='Terrasse', numbers=[seq])))
    parked(task)
    assert states_window(waiting(window, task)[0]['id']) is True
    ok(decide(window, task, waiting(window, task)[0]['id'], True))
    mark, = show(window, chat)['marks']
    assert mark['label'] == 'Terrasse'
    ok(window.client.delete(f"{CHATS}/{chat}/messages/{mark['message']}/mark"))
    assert show(window, chat)['marks'] == []

    # An invitation is hers to allow in the browser: its plan does not say `window`, and the window neither sees nor answers it.
    ok(asks_alone(window, chat, 'Lad jemanden ein'))
    inviting = claimed(turns(window)[-1]['id'])
    tool_dispatch.invoke(inviting, 'lumen_chat_write', dict(chat=chat, guest=dict(name='Frau Keller')))
    parked(inviting)
    invitation, = waiting(carl, inviting)
    assert states_window(invitation['id']) is None and waiting(window, inviting) == []
    assert decide(window, inviting, invitation['id'], True).status_code == 403

    # A plan that does not say `window`, or one not asked in a chat: the window neither sees nor answers it.
    other = proposes(window, chat, 'Ohne Chat')
    step, = waiting(carl, other)
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET confirmation=confirmation-'window' WHERE id=%s", (step['id'],))
    assert waiting(window, other) == []
    assert decide(window, other, step['id'], True).status_code == 403
    assert decide(window, other, step['id'], False).status_code == 403
    # Such a card (one asked before this said `window`) is still hers to answer where she sees every card.
    assert [card['id'] for card in waiting(carl, other)] == [step['id']]
    elsewhere = running_task(carl.account, tools_enabled=True)
    tool_dispatch.invoke(elsewhere, 'lumen_chat_write', dict(chat=chat, text='Aus dem Gespräch'))
    parked(elsewhere)
    step, = waiting(carl, elsewhere)
    assert waiting(window, elsewhere) == []
    assert decide(window, elsewhere, step['id'], True).status_code == 403
    assert window.client.get(f"/api/tasks/{task['id']}/proposals").status_code == 403


def test_a_phone_with_the_right_chat_alone_answers_chat_steps_and_nothing_else():
    phone, anna, identity = phone_of('Anna')
    ben = person('Ben')
    chat = group(anna, ben)
    task = proposes(anna, chat, 'Vom Handy erlaubt')
    elsewhere = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(elsewhere, 'lumen_chat_write', dict(chat=chat, text='Aus dem Gespräch'))
    parked(elsewhere)
    rights(anna.client, identity, ['chat'])
    other, = waiting(anna, elsewhere)
    assert waiting(phone, elsewhere) == []
    assert decide(phone, elsewhere, other['id'], True).status_code == 403
    step, = waiting(phone, task)
    ok(decide(phone, task, step['id'], True))
    assert show(phone, chat)['messages'][-1]['text'] == 'Vom Handy erlaubt'
    assert phone.client.get(f"/api/tasks/{task['id']}/proposals").status_code == 403
    rights(anna.client, identity, ['notes'])
    assert phone.client.get(f"/api/tasks/{elsewhere['id']}/tool-approvals").status_code == 403


def follow(server, client, after):
    return server.stream('GET', '/bridge/events/stream', params=dict(after=after),
                         headers=dict(Authorization=client.headers['Authorization']))


def said(lines, *wanted):
    """The frames until each wanted area or event has come, as (event, data)."""
    frames = []
    for _ in range(20):
        fields = dict(line.split(': ', 1) for line in read_frame(lines).splitlines() if ': ' in line)
        if 'event' in fields:
            frames.append((fields['event'], json.loads(fields['data'])))
        if frames and set(wanted) <= {data.get('area', event) for event, data in frames}:
            return frames
    raise AssertionError(frames)


def test_the_paired_computer_follows_the_event_stream_instead_of_asking_again_and_again(rust_server):
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'notifications'])
    other_owner, other_user, other_device, other, dora = desktop_of('Dora', ['chat', 'notifications'])
    plain_owner, plain_user, plain_device, plain, emil = desktop_of('Emil', ['notifications'])
    ben = person('Ben')
    chat = group(ben, carl)
    own = group(ben, emil, name='Ohne Recht')
    with connection() as db:
        after = db.execute('SELECT coalesce(max(id),0) id FROM events').fetchone()['id']
    assert native.get('/api/desktop/events/stream').status_code in (401, 403)
    assert owner.get('/bridge/events/stream').status_code in (401, 403)
    ok(send(ben, chat, 'Neu fuer Carl'))
    ok(send(ben, own, 'Neu fuer Emil'))

    with follow(rust_server, native, after) as response:
        assert response.status_code == 200, response.read()
        lines = response.iter_lines()
        frames = said(lines, 'chat', 'notifications')
        assert set(frames[0][1]['areas']) == {'chat', 'notifications'}
        assert [data.get('resource_id') for event, data in frames if data.get('area') == 'chat'] == [chat]
        assert 'Neu fuer Carl' not in json.dumps(frames)
        # Revoked, the open channel ends.
        ok(owner.delete('/api/devices/' + device['id']))
        assert said(lines, 'revoked')[-1][0] == 'revoked'
    assert native.get('/bridge/events/stream').status_code in (401, 403)

    # Somebody else's chat says nothing to her computer; without the right "chat" her own says nothing either.
    for client, sees in ((other, []), (plain, ['notifications'])):
        with follow(rust_server, client, after) as response:
            lines = response.iter_lines()
            ok(send(ben, chat if client is other else own, 'Noch eins'))
            ok(client.post('/bridge/notifications/reminders',
                           json=dict(title='Marke', due='2027-01-01T00:00:00Z', idempotency_key=str(uuid.uuid4()))))
            with connection() as db:
                newest = db.execute('SELECT max(id) id FROM events').fetchone()['id']
            frames = []
            while not frames or frames[-1][1].get('id', frames[-1][1].get('cursor', 0)) < newest:
                frames += said(lines)
            assert 'notifications' in [data.get('area') for event, data in frames]
            assert not [data for event, data in frames if data.get('area') == 'chat']


def test_opening_a_drive_folder_up_from_a_chat_needs_the_right_to_change_shares():
    """„Zum Lesen freigeben“ is Drive's sharing: the browser, a phone with `drive_sharing`, never a desktop."""
    phone, anna, identity = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'drive', 'drive_sharing'])
    ben = person('Ben')

    def shares(who):
        """Her folder in a chat with Ben: the way to open it up."""
        chat = group(who, ben)
        thing = folder(who, 'Akten')
        sent = ok(post(who, chat, ref('folder', thing)))
        message = show(who, chat)['messages'][-1]['id']
        assert sent and ok(who.client.get(f"/api/drive/shares/folder/{thing['id']}"))['members'] == []
        return chat, message, thing, f'{CHATS}/{chat}/messages/{message}/access'

    chat, message, thing, path = shares(anna)
    for areas in (['chat', 'drive'], ['chat', 'drive_sharing']):
        rights(anna.client, identity, areas)
        assert phone.client.post(path, json=ref('folder', thing)).status_code == 403, areas
    rights(anna.client, identity, ['chat', 'drive'])
    link, = links(phone, chat, message)
    assert link['blind'] == [ben.id] and 'share' not in link, 'no button that would be refused'
    assert ok(anna.client.get(f"/api/drive/shares/folder/{thing['id']}"))['members'] == []
    rights(anna.client, identity, ['chat', 'drive', 'drive_sharing'])
    assert links(phone, chat, message)[0]['share'] is True
    assert ok(phone.client.post(path, json=ref('folder', thing))) == dict(people=[ben.id])

    chat, message, thing, path = shares(carl)
    window = app_client(native, user, device, 'chat')
    assert window.post(path, json=ref('folder', thing)).status_code == 403
    assert native.post(path, json=ref('folder', thing)).status_code in (401, 403)
    assert ok(carl.client.get(f"/api/drive/shares/folder/{thing['id']}"))['members'] == []


def test_the_desktop_window_loads_a_chat_that_holds_her_own_reference():
    owner, user, device, native, anna = desktop_of('Anna', ['chat', 'notes', 'drive', 'drive_sharing'])
    ben = person('Ben')
    chat = group(anna, ben)
    ok(post(anna, chat, ref('note', note(anna, 'Nur meine Notiz')), ref('folder', folder(anna, 'Akten'))))
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'), id=anna.id)
    mine = {row['kind']: row for row in links(window, chat)}
    assert mine['note']['title'] == 'Nur meine Notiz' and mine['note']['blind'] == [ben.id]
    assert mine['folder']['blind'] == [ben.id] and 'share' not in mine['folder']


def test_a_chat_window_without_the_right_tasks_learns_only_that_steps_wait_for_her_yes():
    owner, user, device, native, carl = desktop_of('Carl', ['chat'])
    chat = group(carl, person('Ben'))
    ok(asks_alone(carl, chat, 'Leg die Notiz an.'))
    task = turns(carl)[-1]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Fertig' WHERE id=%s", (task['id'],))
        db.execute("INSERT INTO acts(id,user_id,task_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,%s,'tool','files','Änderung von Lumen','[]',"
                   "'{\"kind\":\"tool\",\"tool\":\"lumen_drive_create_folder\",\"arguments\":{\"name\":\"Ablage\"}}',true,'proposed')", (uuid.uuid4(), carl.id, task['id']))
    run, = show(carl, chat)['runs']
    assert (run['waiting'], run['steps'], run['result']) == (1, 1, 'Fertig')
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'))
    run, = show(window, chat)['runs']
    # The steps themselves and the answer stay closed to it; that something waits does not.
    assert (run['waiting'], run['steps'], run['result']) == (1, None, None)
    with connection() as db:
        db.execute("UPDATE acts SET state='declined' WHERE task_id=%s", (task['id'],))
    assert show(window, chat)['runs'][0]['waiting'] == 0


def test_without_the_right_tasks_a_chat_tells_nothing_of_what_lumen_was_asked_and_answered():
    phone, anna, identity = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl', ['chat'])
    ben = person('Ben')
    chat = group(anna, ben, carl)

    def answered(who):
        ok(asks_alone(who, chat, 'Was habe ich versprochen?'))
        task = turns(who)[-1]
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed',result='Den Keller' WHERE id=%s", (task['id'],))

    def told(who):
        run, = show(who, chat)['runs']
        assert run['state'] == 'completed'
        return run['question'], run['result']

    answered(anna)
    answered(carl)
    nothing, all_of_it = (None, None), ('Was habe ich versprochen?', 'Den Keller')
    assert told(anna) == told(carl) == all_of_it
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'))
    assert told(window) == nothing
    rights(anna.client, identity, ['chat'])
    assert told(phone) == nothing
    rights(anna.client, identity, ['chat', 'tasks'])
    assert told(phone) == all_of_it
    rights(owner, device['id'], ['chat', 'tasks'])
    window = SimpleNamespace(client=app_client(native, user, device, 'chat'))
    assert told(window) == all_of_it


def test_meetings_on_her_own_devices_need_the_right_chat_and_later_stops_the_ringing_everywhere(livekit):
    phone, anna, identity = phone_of('Anna')
    owner, user, device, native, carl = desktop_of('Carl', ['chat', 'notifications'])
    ben = person('Ben')
    for who in (anna, carl):
        delivery(who)
    chat = group(ben, anna, carl)
    window = app_client(native, user, device, 'chat')
    meeting = ok(ben.client.post(f'{CHATS}/{chat}/meetings', json=dict(title='')))['id']

    # A phone and a chat window see it ringing, join it, and may start and end one.
    for client in (phone.client, window):
        row, = ok(client.get('/api/meetings'))['meetings']
        assert row['id'] == meeting and row['ring']['from'] == 'Ben'
    # The desktop says "Später" with the token it has: its notice read.
    notice, = [row for row in ok(native.get('/bridge/notifications'))['items'] if row['origin'].get('meeting') == meeting]
    assert notice['origin']['ring']
    ok(native.post(f"/bridge/notifications/{notice['id']}", json=dict(revision=notice['state_revision'], read=True)))
    assert ok(window.get('/api/meetings'))['meetings'][0]['ring'] is None

    ok(phone.client.post(f'/api/meetings/{meeting}/later'))
    assert mitteilung(anna, meeting)['read']
    assert ok(phone.client.post(f'/api/meetings/{meeting}/join'))['token']
    assert ok(window.post(f'/api/meetings/{meeting}/join'))['token']
    pair = ok(phone.client.post(CHATS, json=dict(person=carl.id)))['id']
    theirs = ok(phone.client.post(f'{CHATS}/{pair}/meetings', json=dict(title='')))['id']
    ok(phone.client.post(f'/api/meetings/{theirs}/end'))
    # Carl never answered that one: his desktop still has it, as a missed call that rings no more.
    lost, = [row for row in ok(native.get('/bridge/notifications'))['items'] if row['origin'].get('meeting') == theirs]
    assert (lost['title'], lost['read'], lost['resolved'], lost['origin']['ring_left']) == (
        'Verpasste Besprechung von Anna', False, False, 0)

    # Without the right, and with the bare device token, there is nothing.
    for response in (native.get('/api/meetings'), native.post(f'/api/meetings/{meeting}/join')):
        assert response.status_code in (401, 403), response.text
    rights(anna.client, identity, ['notes'])
    rights(owner, device['id'], ['notes'])
    for client in (phone.client, window):
        assert client.get('/api/meetings').status_code == 403
        assert client.post(f'/api/meetings/{meeting}/later').status_code == 403
        assert client.post(f'/api/meetings/{meeting}/join').status_code == 403
