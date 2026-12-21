"""The chat window of a desktop and the held changes of Lumen (`rust/src/acts.rs`, `Scope::Held`). The window is the
session of the chat app alone (`/api/me` says `chat`, as the installed desktop checks); what Lumen holds for her yes in her
chats it shows and answers with the right its device holds, as her phone does with its own: `tasks`, and her key for a yes
or a way back. Nothing else of the device opens for it."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_auth import account
from test_chat import group, ok, person, send
from test_chat_devices import desktop_of, phone_of, rights
from test_desktop_app_scopes import app_client
from test_desktop_confirmation import OVER, lapse
from test_desktop_seat import DECISION, seat
from test_drive_sharing import create as stored_file
from test_held_changes import ended, others_words_read, steps
from test_inbox_tasks import inbox_target  # noqa: F401
from test_lumen_acts import call, held, stored_step
from test_projects import collection
from test_quiet import quiet
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_tool_rights import notes
from test_woken_after_allowed import holds, model, turns

pytestmark = pytest.mark.usefixtures('isolated_database')


def window_of(areas=('chat', 'tasks')):
    owner, user, device, native, _ = desktop_of('Anna', list(areas))
    return owner, user, device, native, app_client(native, user, device, 'chat')


def step(window, identity):
    return next((row for row in window.get('/api/acts').json() if row['id'] == str(identity)), None)


def test_a_chat_window_of_a_device_with_tasks_lists_the_changes_lumen_holds_for_her_yes():
    owner, user, _, _, window = window_of()
    waiting = held(owner, user, 'lumen_notes_create', dict(title='Zählertausch', body='Donnerstag'))
    listed = window.get('/api/acts')
    assert listed.status_code == 200, listed.text
    assert step(window, waiting)['can_decide'] is True
    # What the installed desktop checks of its window: the session is of the chat alone.
    profile = window.get('/api/me').json()['user']
    assert profile['capabilities'] == ['chat'] and profile['desktop_app'] == 'chat'


def test_her_yes_and_her_way_back_over_the_window_count_only_with_her_key_and_her_confirmation():
    owner, user, device, _, window = window_of()
    waiting = held(owner, user, 'lumen_notes_create', dict(title='Zählertausch', body='Donnerstag'))
    # The device token alone issued this window: no yes and no no, and nothing happens.
    for allow in (True, False):
        refused = window.post(f'/api/acts/{waiting}/decision', json=dict(allow=allow))
        assert refused.status_code == 403 and DECISION in refused.json()['detail'], refused.text
    assert step(window, waiting)['state'] == 'proposed' and notes(user, 'Zählertausch') == 0
    seat(device['id'])
    taken = window.post(f'/api/acts/{waiting}/decision', json=dict(allow=True))
    assert taken.status_code == 200 and taken.json()['state'] == 'done', taken.text
    assert notes(user, 'Zählertausch') == 1
    # Her confirmation of the desktop is over: reading goes on, taking back does not.
    lapse(device['id'])
    assert step(window, waiting)['can_undo'] is True
    over = window.post(f'/api/acts/{waiting}/undo')
    assert over.status_code == 403 and OVER in over.json()['detail'], over.text
    assert notes(user, 'Zählertausch') == 1
    with connection() as db:
        db.execute("UPDATE devices SET confirmed_until=now()+interval '1 day' WHERE id=%s", (device['id'],))
    back = window.post(f'/api/acts/{waiting}/undo')
    assert back.status_code == 200 and back.json()['state'] == 'undone', back.text
    assert notes(user, 'Zählertausch') == 0
    # The way back of a step of another kind goes the same way.
    due = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    reminder = held(owner, user, 'lumen_notification_remind', dict(title='Unterlagen ans Steuerbüro', due=due))
    assert window.post(f'/api/acts/{reminder}/decision', json=dict(allow=True)).json()['state'] == 'done'
    assert window.post(f'/api/acts/{reminder}/undo').json()['state'] == 'undone'
    # A no is hers too, with her key.
    declined = held(owner, user, 'lumen_notes_create', dict(title='Nein', body='x'))
    assert window.post(f'/api/acts/{declined}/decision', json=dict(allow=False)).json()['state'] == 'declined'
    assert notes(user, 'Nein') == 0


def test_a_window_whose_device_holds_no_tasks_and_every_other_window_sees_and_decides_nothing():
    owner, user, _, _, window = window_of(['chat'])
    waiting = held(owner, user, 'lumen_notes_create', dict(title='Nie', body='x'))
    for response in (window.get('/api/acts'), window.post(f'/api/acts/{waiting}/decision', json=dict(allow=True)),
                     window.post(f'/api/acts/{waiting}/undo')):
        assert response.status_code == 403, response.text
    # A device with `tasks` opens nothing of it for the window of another app.
    owner, user, device, native, window = window_of(['chat', 'notes', 'tasks'])
    waiting = held(owner, user, 'lumen_notes_create', dict(title='Nie', body='x'))
    seat(device['id'])
    other = app_client(native, user, device, 'notes')
    for response in (other.get('/api/acts'), other.post(f'/api/acts/{waiting}/decision', json=dict(allow=True))):
        assert response.status_code == 403, response.text
    assert notes(user, 'Nie') == 0
    # The levels of what Lumen may do alone stay hers in the browser and on the phone, and so do the other routes of the area.
    for response in (window.get('/api/acts/levels'), window.put('/api/acts/levels', json=dict(revision=0, autonomous=True)),
                     window.get('/api/routines')):
        assert response.status_code == 403, response.text


def test_the_right_is_the_one_the_device_holds_now_and_the_window_ends_with_the_device():
    owner, user, device, native, window = window_of()
    waiting = held(owner, user, 'lumen_notes_create', dict(title='Nie', body='x'))
    assert window.get('/api/acts').status_code == 200
    # The owner takes `tasks` away: the window that was open reads nothing at once, and a new one has no right either.
    path = f"/api/devices/{device['id']}/data-access"
    saved = owner.put(path, json={'areas': ['chat'], 'revision': owner.get(path).json()['revision']})
    assert saved.status_code == 200, saved.text
    assert window.get('/api/acts').status_code in (401, 403)
    assert window.post(f'/api/acts/{waiting}/decision', json=dict(allow=True)).status_code in (401, 403)
    assert app_client(native, user, device, 'chat').get('/api/acts').status_code == 403
    assert notes(user, 'Nie') == 0
    # Given back, a new window reads again; the device withdrawn, every window of it is over.
    saved = owner.put(path, json={'areas': ['chat', 'tasks'], 'revision': owner.get(path).json()['revision']})
    assert saved.status_code == 200, saved.text
    again = app_client(native, user, device, 'chat')
    assert again.get('/api/acts').status_code == 200
    assert owner.delete(f"/api/devices/{device['id']}").status_code == 200
    assert again.get('/api/acts').status_code in (401, 403)


def test_the_window_reaches_no_change_of_another_person():
    owner, user, device, _, window = window_of()
    stranger = held_by_stranger()
    seat(device['id'])
    assert window.get('/api/acts').status_code == 200 and step(window, stranger) is None
    for path, body in ((f'/api/acts/{stranger}/decision', dict(allow=True)), (f'/api/acts/{stranger}/undo', None),
                       (f'/api/acts/{uuid4()}/decision', dict(allow=True))):
        refused = window.post(path, json=body) if body else window.post(path)
        assert refused.status_code == 404, refused.text


def held_by_stranger():
    client, user = account()
    return held(client, user, 'lumen_notes_create', dict(title='Fremd', body='x'))


def test_the_task_a_desktop_reads_counts_the_changes_that_wait_for_her_yes():
    owner, user, device, native, _ = desktop_of('Anna', ['chat', 'tasks'])
    made = native.post('/bridge/tasks', json=dict(prompt='Hallo', idempotency_key=str(uuid4())))
    assert made.status_code == 200, made.text
    task = made.json()['id']
    assert native.get(f'/bridge/tasks/{task}').json()['waiting'] == 0
    waiting = stored_step(user, 'tool', 'notes', call('Zähler'), 'Zähler')
    with connection() as db:
        db.execute("UPDATE acts SET task_id=%s WHERE id=%s", (task, waiting))
    assert native.get(f'/bridge/tasks/{task}').json()['waiting'] == 1
    # What was decided, or has lapsed, waits no more.
    with connection() as db:
        db.execute("UPDATE acts SET state='declined' WHERE id=%s", (waiting,))
    assert native.get(f'/bridge/tasks/{task}').json()['waiting'] == 0


def taken_back_file(client, user):
    """The way back of a copy in Drive: what her yes made is trashed again. Returns the answer and whether it is trashed."""
    name = f'Kopie {uuid4()}.txt'
    file = stored_file(user, name)
    made = dict(kind='tool', tool='lumen_drive_copy', back='file', arguments=dict(id=str(file['id']), revision=1, name=name))
    identity = stored_step(user, 'tool', 'files', made, 'Kopie', state='done')
    with connection() as db:
        db.execute("UPDATE acts SET undo=%s,result='{}' WHERE id=%s", (Jsonb(dict(op='file', file=str(file['id']), name=name, revision=file['revision'], folder_id=None)), identity))
    answer = client.post(f'/api/acts/{identity}/undo')
    with connection() as db:
        return answer.status_code, db.execute('SELECT trashed FROM files WHERE id=%s', (file['id'],)).fetchone()['trashed']


def test_the_way_back_of_a_file_over_the_window_needs_the_drive_of_its_device_as_on_the_phone():
    # Her phone with `tasks` but no Drive may not trash a file; the window of the same device may not either.
    phone, anna, identity = phone_of('Anna')
    rights(anna.client, identity, ['chat', 'tasks'])
    refused_on_phone = taken_back_file(phone.client, anna.account)
    assert refused_on_phone[1] is False and refused_on_phone[0] >= 400
    for given, wanted in ((['chat', 'tasks'], refused_on_phone), (['chat', 'tasks', 'drive'], (200, True))):
        owner, user, device, _, window = window_of(given)
        seat(device['id'])
        assert taken_back_file(window, user) == wanted, given
    # Her phone with Drive does.
    rights(anna.client, identity, ['chat', 'tasks', 'drive'])
    assert taken_back_file(phone.client, anna.account) == (200, True)


def test_the_way_back_of_a_change_of_a_project_goes_as_on_the_phone():
    phone, anna, identity = phone_of('Anna')
    rights(anna.client, identity, ['chat', 'tasks'])
    owner, user, device, _, window = window_of()
    seat(device['id'])
    for client, who, account_client in ((phone.client, anna.account, anna.client), (window, user, owner)):
        project = ok(account_client.post('/api/project-collections', json=dict(id=str(uuid4()), title='Haus')))['id']
        note = ok(account_client.post('/api/documents', json=dict(kind='note', title='Notiz', body='x', ai_allowed=True)))['id']
        with connection() as db:
            revision = db.execute('SELECT revision FROM project_collections WHERE id=%s', (project,)).fetchone()['revision']
        waiting = held(account_client, who, 'lumen_project_link', dict(project_id=project, revision=revision, kind='note', resource_id=note))
        assert client.post(f'/api/acts/{waiting}/decision', json=dict(allow=True)).status_code == 200
        assert client.post(f'/api/acts/{waiting}/undo').json()['state'] == 'undone'


def test_her_yes_and_her_no_in_the_window_wake_the_conversation_once_as_in_the_browser(rust_server, monkeypatch, tmp_path):
    # What she answers over the window is told to the conversation of its run like an answer in the browser (`acts::woken`):
    # the wake is made in the session of the window, which is the chat alone, so it takes the same right as the answer.
    asked = model(monkeypatch, tmp_path, 'Der Ordner liegt bereit.')
    _, user, device, native, anna = desktop_of('Anna', ['chat', 'tasks'])
    window = app_client(native, user, device, 'chat')
    seat(device['id'])
    ben = person('Ben')

    def answered(client, allow):
        run = others_words_read(anna, ben)
        holds(run, 'lumen_drive_create_folder', dict(name=f'Ablage {uuid4()}'))
        waiting, = steps(anna, run)
        ended(run)
        assert len(turns(run)) == 1, 'a waiting step wakes nothing'
        done = client.post(f"/api/acts/{waiting['id']}/decision", json=dict(allow=allow))
        assert done.status_code == 200, done.text
        # Once: a second answer to the same step is refused and wakes nothing.
        assert client.post(f"/api/acts/{waiting['id']}/decision", json=dict(allow=allow)).status_code == 409
        assert len(turns(run)) == 2
        return run, turns(run)[1]

    same = ('kind', 'state', 'watched', 'asked', 'actor_id', 'tool_device_id', 'engine_trace', 'tools_enabled')
    for allow, told in ((True, 'done'), (False, 'declined')):
        _, in_browser = answered(anna.client, allow)
        run, woken = answered(window, allow)
        assert woken['parent_id'] == run['id'] and woken['engine_trace']['woken'] is True and told in woken['prompt'], woken['prompt']
        # The turn she wakes from the window is the turn she wakes from the browser.
        assert {key: woken[key] for key in same} == {key: in_browser[key] for key in same}
    # And it runs: the conversation hears how it ended, and its answer stands where she reads.
    native_worker.execute(str(woken['id']))
    assert asked and 'declined' in asked[-1], asked
    answer = anna.client.get(f"/api/conversations/{run['conversation_id']}").json()
    assert (answer['id'], answer['result']) == (str(woken['id']), 'Der Ordner liegt bereit.')


EVERY = ['chat', 'tasks', 'notes', 'memory', 'drive', 'projects', 'code', 'inbox', 'notifications', 'services', 'photos', 'media']
# One read of each area the window must not reach (notes, mail, settings, code runs, projects, files, memory, photos, audio),
# and the other routes of `tasks` that are not the steps themselves.
READS = ['/api/documents', '/api/inbox/accounts', '/api/inbox/drafts', '/api/inbox/preferences', '/api/sync-preferences',
         '/api/notifications/preferences', '/api/notifications/delivery', '/api/memory/preferences', '/api/code-library',
         '/api/project-collections', '/api/drive/browse', '/api/photos/albums', '/api/media/library', '/api/tasks',
         '/api/routines', '/api/acts/levels', '/api/automation-budget']


def test_a_window_of_a_device_that_holds_every_area_still_reaches_only_the_chat_and_the_steps_of_lumen():
    owner, user, device, native, window = window_of(EVERY)
    seat(device['id'])
    # What the installed desktop checks of its window stays true: the session is of the chat alone, whatever the device holds.
    profile = window.get('/api/me').json()['user']
    assert profile['capabilities'] == ['chat'] and profile['desktop_app'] == 'chat'
    for path in READS:
        # The route exists and the browser of the same person reads it, so the 403 of the window is the window's.
        assert owner.get(path).status_code in (200, 204), (path, owner.get(path).status_code)
        assert window.get(path).status_code == 403, (path, window.get(path).status_code, window.get(path).text)
    # No note, no mail, no change of a setting, no run of the code app, however the device is.
    writes = (('post', '/api/documents', dict(kind='note', title='Nie', body='x')),
              ('post', '/api/inbox/drafts', dict(account_id=str(uuid4()), to=['a@test.invalid'], subject='Nie', body='x')),
              ('put', '/api/sync-preferences', dict(profile=dict(language='en'), revision=0)),
              ('post', '/api/tasks', dict(prompt='Nie', idempotency_key=str(uuid4()))),
              ('post', '/api/routines', dict(name='Nie', prompt='x')))
    for method, path, body in writes:
        answer = getattr(window, method)(path, json=body)
        assert answer.status_code == 403, (path, answer.status_code, answer.text)
    assert notes(user, 'Nie') == 0
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE prompt='Nie'").fetchone()['n'] == 0
    # The one thing the device's `tasks` opens is the steps of Lumen (listing them reads, nothing else of the right does).
    assert window.get('/api/acts').status_code == 200


def ways(client, user, owner, title):
    """Her yes and her way back for an Aufgabe, a project's Aufgabe, a project's change and a quiet time, answered over `client`
    (the steps are held for the account of `owner`, her browser)."""
    anna = SimpleNamespace(client=owner, id=str(user['id']), account=user)
    ben = person('Ben')
    chat = group(anna, ben)
    ok(send(ben, chat, 'Bitte das Haus pflegen.'))
    project = collection(owner, title)['id']

    def revision():
        with connection() as db:
            return db.execute('SELECT revision FROM project_collections WHERE id=%s', (project,)).fetchone()['revision']

    def hold(name, arguments):
        task = running_task(user, tools_enabled=True)
        tool_dispatch.invoke(task, 'lumen_chat_read', dict(chat=chat))
        assert tool_dispatch.invoke(task, name, arguments)['done'] is False, name
        return steps(anna, task)[0]['id']

    def ends(identity):
        yes = client.post(f'/api/acts/{identity}/decision', json=dict(allow=True))
        back = client.post(f'/api/acts/{identity}/undo')
        return yes.status_code, yes.json().get('state'), back.status_code, back.json().get('state')

    done = [ends(hold('lumen_inbox_task_create', dict(title='Angebot teilen'))),
            ends(hold('lumen_project_task_create', dict(project_id=project, title='Zähler ablesen'))),
            ends(hold('lumen_project_update', dict(project_id=project, revision=revision(), title=f'{title} und Hof', notes='', archived=False)))]
    task = running_task(user, tools_enabled=True)
    quiet(task, ruhe_durch=[])
    return done + [ends(steps(anna, task)[0]['id'])]


def test_the_other_steps_and_their_ways_back_go_in_the_window_as_on_the_phone_and_in_the_browser(rust_server, inbox_target):
    # The phone with the same rights is the measure (a browser has no limit of a device, so it cannot show a loosening).
    phone, anna, identity = phone_of('Anna')
    rights(anna.client, identity, ['chat', 'tasks'])
    on_phone = ways(phone.client, anna.account, anna.client, 'Haus Handy')
    owner, user, device, native, _ = desktop_of('Carl', ['chat', 'tasks'])
    in_browser = ways(owner, user, owner, 'Haus Browser')
    window = app_client(native, user, device, 'chat')
    seat(device['id'])
    in_window = ways(window, user, owner, 'Haus Fenster')
    assert on_phone == [(200, 'done', 200, 'undone')] * 4, on_phone
    assert in_browser == in_window == on_phone, (on_phone, in_browser, in_window)
