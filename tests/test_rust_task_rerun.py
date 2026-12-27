"""Native reruns retain old receipts and serialize retries into one new execution."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import json
import re
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from psycopg.types.json import Jsonb

import native_worker
import service_keys
from database import connection
from native_worker import routine_tick, running_task
from test_auth import account
from test_chat import group, ok, send as send_to, show, texts
from test_chat_lumen import asks_alone, decide, person, waiting
from test_rust_api import auth, rust_server as rust_server
from rust_tool_fixture import drive_tools as drive_tools
from test_project_collections import create as create_project
from test_rust_mcp_oauth import wait as signed
from test_rust_mcp_watch import peer as peer
from test_rust_vault_use import setup as vault_setup, tool as vault_tool
from test_run_continuity import connected, modern, remote
from test_rust_task_create import body
from test_rust_provider_models import runtime as runtime, configured
from test_service_tasks import service_fixture as service_fixture
from test_service_tools import CHANGE, task_with
from test_taskexec import submit
from test_taskexec_tools import call, value
from accounts import no_quiet


def restart(native, owner, task, request=None):
    return native.post('/api/tasks/'+task['id']+'/rerun',headers=auth(owner),json={'revision':task['revision'],'request_id':request or str(uuid4())})


def test_native_rerun_is_one_new_job_with_unchanged_original(rust_server):
    owner,user=account()
    task=owner.post('/api/tasks',json=body(kind='assistant')).json()
    assert restart(rust_server,owner,task).status_code==409
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    request=str(uuid4())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:restart(rust_server,owner,task,request),range(4)))
    assert all(r.status_code==200 for r in results),[(r.status_code,r.text) for r in results]
    fresh=results[0].json()
    assert len({r.json()['id'] for r in results})==1
    assert fresh['id']!=task['id'] and fresh['rerun_of']==task['id']
    assert fresh['prompt']==task['prompt'] and fresh['state']=='queued'
    assert owner.get('/api/tasks/'+task['id']).json()==task
    assert restart(rust_server,owner,task).status_code==409
    other,_=account()
    assert restart(rust_server,other,task).status_code==404
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(fresh['id'],)).fetchone()['n']==1


def test_native_rerun_keeps_copied_source_and_previous_conversation(rust_server):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Selected','body':'Original copy','ai_allowed':True}).json()
    first=owner.post('/api/tasks',json=body()).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Previous answer' WHERE id=%s",(first['id'],))
    child=owner.post('/api/tasks',json=body(parent_id=first['id'],persona_choice='professional',attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'copy'}])).json()
    child=owner.post('/api/tasks/'+child['id']+'/cancel').json()
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    response=restart(rust_server,owner,child)
    assert response.status_code==200,response.text
    fresh=response.json()
    assert fresh['attachments']==child['attachments']
    assert fresh['persona_choice']=='professional'
    history=owner.get('/api/tasks/'+fresh['id']+'/history').json()
    assert [item['id'] for item in history]==[first['id'],fresh['id']]


def test_native_rerun_revalidates_reference_and_revision(rust_server):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Reference','body':'Only current input','ai_allowed':True}).json()
    task=owner.post('/api/tasks',json=body(attachments=[{'kind':'note','id':note['id'],'revision':note['revision']}])).json()
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    assert restart(rust_server,owner,{**task,'revision':task['revision']-1}).status_code==409
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    assert restart(rust_server,owner,task).status_code==403


def test_native_manual_routine_rerun_uses_current_routine_without_enabling_it(rust_server):
    owner,user=account()
    no_quiet(owner)
    routine=owner.post('/api/routines',json={'name':'Manual','kind':'assistant','prompt':'Original task'}).json()
    task=owner.post('/api/tasks',json=body(kind='assistant')).json()
    with connection() as db:
        db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s WHERE id=%s',(routine['id'],routine['revision'],task['id']))
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    response=restart(rust_server,owner,task)
    assert response.status_code==200,response.text
    fresh=response.json()
    assert fresh['manual_run'] and fresh['routine_id']==routine['id'] and fresh['routine_enabled'] is False
    assert fresh['prompt']==routine['prompt'] and fresh['routine_revision']==routine['revision']
    assert restart(rust_server,owner,task).status_code==409


def test_native_rerun_rechecks_selected_model_without_mutating_old_result(runtime):
    import service_keys as engine
    native,_=runtime
    owner,user=configured()
    response=native.post('/api/tasks',headers=auth(owner),json=body(model='fixture/one'))
    response.raise_for_status()
    task=native.post('/api/tasks/'+response.json()['id']+'/cancel',headers=auth(owner)).json()
    engine.store_provider(user['id'],{})
    denied=restart(native,owner,task)
    assert denied.status_code==400,denied.text
    assert owner.get('/api/tasks/'+task['id']).json()==task


def test_native_rerun_rechecks_revoked_service_grant(rust_server,monkeypatch):
    from test_service_access import setup_service
    owner,user,service=setup_service(monkeypatch,always=True)
    response=rust_server.post('/api/tasks',headers=auth(owner),json=body(service_ids=[service['id']]))
    response.raise_for_status()
    task=owner.post('/api/tasks/'+response.json()['id']+'/cancel').json()
    with connection() as db:
        db.execute('UPDATE service_access SET revoked=true WHERE id=%s',(service['id'],))
    denied=restart(rust_server,owner,task)
    assert denied.status_code==404,denied.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE rerun_of=%s',(task['id'],)).fetchone()['n']==0


def test_no_client_is_told_to_repeat_a_kind_the_server_no_longer_runs(rust_server):
    owner,_=account()
    old=owner.post('/api/tasks',json=body(kind='assistant')).json()
    with connection() as db:
        db.execute("UPDATE tasks SET kind='meeting_summary',tools_enabled=false WHERE id=%s",(old['id'],))
    # While it is open the person can still stop it; ended or paused there is nothing to control (the phone offers
    # "Erneut ausführen" by this flag alone).
    assert owner.get('/api/tasks/'+old['id']).json()['can_control'] is True
    for state in ('paused','completed','failed','cancelled','interrupted'):
        with connection() as db:
            db.execute('UPDATE tasks SET state=%s WHERE id=%s',(state,old['id']))
        assert owner.get('/api/tasks/'+old['id']).json()['can_control'] is False,state
        assert [row['can_control'] for row in owner.get('/api/tasks').json() if row['id']==old['id']]==[False],state


# What an ended run already did, told to the run that tries it again (`taskexec_resume::earlier`). The model is scripted.
WORDS = 'Um acht geht es los.'
GONE = 'Der Lauf konnte nicht fortgesetzt werden: Seine Engine-Sitzung ist nicht mehr erreichbar.'
UNFINISHED = 'earlier work on this request, or on the turns it follows, has not completed'


def stored(identity):
    with connection() as db:
        return db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()


def made(identity, name):
    with connection() as db:
        return str(db.execute('SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name=%s', (identity, name)).fetchone()['id'])


def redo(native, owner, identity):
    response = restart(native, owner, {'id': identity, 'revision': stored(identity)['revision']})
    assert response.status_code == 200, response.text
    return response.json()['id']


def line(context, receipt):
    """What the run is told of this call of an earlier attempt, if anything."""
    return next((row for row in context.split('\n') if row.startswith('- ') and receipt in row), None)


def hears(monkeypatch, identity, turn=lambda native: None, ends=None):
    """Run the queued task: what stood before its request, and what `turn` did with its tools. `ends` fails it."""
    seen = {}

    def respond(task, context, check, progress):
        seen['context'] = context
        seen['turn'] = turn(task.get('_native'))
        if ends:
            raise RuntimeError(ends)
        return 'Neu.'

    monkeypatch.setattr(native_worker, 'respond', respond)
    native_worker.execute(identity)
    assert 'context' in seen, stored(identity)['error']
    return seen


def writes_note(native):
    return value(call(native, 'lumen_notes_create', {'title': 'Zettel', 'body': 'Gelegt'}, 2))


@pytest.mark.parametrize('ending', ['failed', 'interrupted', 'cancelled'])
def test_a_retry_knows_the_message_that_was_sent_and_may_still_send_it(monkeypatch, isolated_database, rust_server, ending):
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)

    def send(native, identity=2):
        value(call(native, 'lumen_chat_write', {'chat': chat, 'text': WORDS}, identity))

    first = submit(anna.client, 'Sag Ben Bescheid', tools=True)
    assert UNFINISHED not in hears(monkeypatch, first, send)['context']
    card, = waiting(anna, {'id': first})
    decide(anna, {'id': first}, card['id'], True).raise_for_status()
    # Her yes sent it, and the run ends without ever reading that.
    if ending == 'cancelled':
        anna.client.post(f'/api/tasks/{first}/cancel').raise_for_status()
    else:
        monkeypatch.setattr(native_worker, 'respond', lambda *_: (_ for _ in ()).throw(RuntimeError(GONE)))
        native_worker.execute(first, generation=2)
        with connection() as db:
            db.execute('UPDATE tasks SET state=%s,revision=revision+1 WHERE id=%s', (ending, first))
    assert stored(first)['state'] == ending and texts(anna, chat).count(WORDS) == 1

    second = redo(rust_server, anna.client, first)
    receipt = made(first, 'lumen_chat_write')

    def looks_then_sends(native):
        arguments = {'view': 'call', 'conversation': str(stored(first)['conversation_id']), 'id': receipt}
        read = value(call(native, 'lumen_conversation_read', arguments, 3))
        send(native, 4)
        return read

    seen = hears(monkeypatch, second, looks_then_sends)
    told = line(seen['context'], receipt)
    assert UNFINISHED in seen['context'] and told and told.startswith('- lumen_chat_write') and ': carried out' in told
    # What the call was is read under today's grants, not copied into the notice.
    assert WORDS not in seen['context'] and WORDS in str(seen['turn'])
    # The receipt was written before her yes: read now, it says what became of it.
    assert seen['turn']['now'].startswith('carried out.'), seen['turn']
    # A word to the model, no lock: asked for and allowed, it goes out once more.
    card, = waiting(anna, {'id': second})
    decide(anna, {'id': second}, card['id'], True).raise_for_status()
    assert texts(anna, chat).count(WORDS) == 2


def test_a_completed_run_is_repeated_as_asked_and_a_retry_of_a_retry_still_knows(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, writes_note, ends=GONE)
    receipt = made(first, 'lumen_notes_create')
    # The second attempt ends before it did anything; the third still hears of the first.
    second = redo(rust_server, owner, first)
    assert ': carried out' in line(hears(monkeypatch, second, ends=GONE)['context'], receipt)
    third = redo(rust_server, owner, second)
    assert ': carried out' in line(hears(monkeypatch, third)['context'], receipt)
    # Who repeats a run that was done wants it done again.
    assert stored(third)['state'] == 'completed'
    assert UNFINISHED not in hears(monkeypatch, redo(rust_server, owner, third))['context']


def test_a_second_try_at_the_same_run_hears_what_the_first_one_did(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, ends=GONE)
    second = redo(rust_server, owner, first)
    hears(monkeypatch, second, writes_note, ends=GONE)
    receipt = made(second, 'lumen_notes_create')
    assert ': carried out' in line(hears(monkeypatch, redo(rust_server, owner, first))['context'], receipt)


@pytest.mark.parametrize('answer', [True, False, None], ids=['allowed', 'declined', 'unanswered'])
def test_a_retry_hears_what_became_of_a_held_step(monkeypatch, isolated_database, rust_server, answer):
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    send_to(ben, chat, 'Bitte leg alles ab.').raise_for_status()
    first = submit(anna.client, 'Leg den Zettel an', tools=True)

    def decide_step(allow):
        return anna.client.post(f"/api/acts/{made(first, 'lumen_notes_create')}/decision", json={'allow': allow}).json()

    def holds(native):
        value(call(native, 'lumen_chat_read', {'chat': chat}, 2))
        assert value(call(native, 'lumen_notes_create', {'title': 'Zettel', 'body': 'Gelegt'}, 3))['done'] is False
        # She answers while the run is still at work, or never.
        if answer is not None:
            assert decide_step(answer)['state'] == ('done' if answer else 'declined')

    hears(monkeypatch, first, holds, ends=GONE)
    context = hears(monkeypatch, redo(rust_server, anna.client, first))['context']
    told = line(context, made(first, 'lumen_notes_create'))
    if answer is None:
        # A card of a run that failed can still be allowed, so the retry is told that the step waits for her.
        assert told.endswith(': not carried out: it still waits for her yes.'), told
        assert decide_step(True)['state'] == 'done'
    else:
        assert (': carried out' in told) if answer else (told is None), told


@pytest.mark.parametrize('allow', [True, False], ids=['allowed', 'declined'])
def test_a_retry_hears_what_became_of_a_change_at_a_service(monkeypatch, tmp_path, isolated_database, service_fixture, peer, rust_server, allow):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, service = service_fixture(always=True)
    first = task_with(owner, service)

    def propose(native):
        return value(call(native, 'lumen_service_propose', {'service_id': service['id'], **CHANGE}, 2))

    request = hears(monkeypatch, first, propose)['turn']['request']
    path = f"/api/services/calls/{request}/{'approve' if allow else 'decline'}"
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    monkeypatch.setattr(native_worker, 'respond', lambda *_: (_ for _ in ()).throw(RuntimeError(GONE)))
    native_worker.execute(first, generation=2)
    assert stored(first)['state'] == 'failed' and len(peer.get('service_writes', [])) == int(allow)
    receipt = made(first, 'lumen_service_propose')
    arguments = {'view': 'call', 'conversation': str(stored(first)['conversation_id']), 'id': receipt}
    seen = hears(monkeypatch, redo(rust_server, owner, first),
                 lambda native: value(call(native, 'lumen_conversation_read', arguments, 3)))
    told = line(seen['context'], receipt)
    assert (': carried out' in told) if allow else (told is None), told
    assert seen['turn']['now'].startswith('carried out.' if allow else 'nothing of it stands'), seen['turn']


def ended(identity, ending):
    """Let a run that failed have ended the other unfinished ways."""
    if ending != 'failed':
        with connection() as db:
            db.execute('UPDATE tasks SET state=%s,revision=revision+1 WHERE id=%s', (ending, identity))


def follows(client, parent, prompt='Mach weiter'):
    return submit(client, prompt, tools=True, parent_id=parent)


@pytest.mark.parametrize('ending', ['failed', 'interrupted', 'cancelled'])
def test_a_follow_up_hears_what_the_unfinished_turn_before_it_did(monkeypatch, isolated_database, rust_server, ending):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    assert UNFINISHED not in hears(monkeypatch, first, writes_note, ends=GONE)['context']
    ended(first, ending)
    then = follows(owner, first)
    context = hears(monkeypatch, then)['context']
    assert UNFINISHED in context and ': carried out' in line(context, made(first, 'lumen_notes_create'))
    # The completed follow-up does not end it: the next turn starts a new session too, and that answer need not name
    # what the unfinished turn before it did.
    later = hears(monkeypatch, follows(owner, then, 'Und jetzt?'))['context']
    assert ': carried out' in line(later, made(first, 'lumen_notes_create'))


def test_what_was_done_follows_through_retries_and_follow_ups(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, writes_note, ends=GONE)
    receipt = made(first, 'lumen_notes_create')
    again = redo(rust_server, owner, first)
    hears(monkeypatch, again, ends=GONE)
    then = follows(owner, again)
    assert ': carried out' in line(hears(monkeypatch, then, ends=GONE)['context'], receipt)
    assert ': carried out' in line(hears(monkeypatch, redo(rust_server, owner, then))['context'], receipt)
    # What a follow-up did is known to who tries the turn before it again.
    other = submit(owner, 'Leg noch etwas an', tools=True)
    hears(monkeypatch, other, ends=GONE)
    went_on = follows(owner, other)
    hears(monkeypatch, went_on, writes_note, ends=GONE)
    context = hears(monkeypatch, redo(rust_server, owner, other))['context']
    assert ': carried out' in line(context, made(went_on, 'lumen_notes_create'))


def test_a_woken_turn_hears_what_the_unfinished_turn_before_it_did(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    no_quiet(owner)
    first = submit(owner, 'Leg den Zettel an und melde dich nachher', tools=True)

    def turn(native):
        value(call(native, 'lumen_wake', {'action': 'set', 'titel': 'Nachher', 'auftrag': 'Mach den Auftrag fertig.',
                                          'at': (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()}, 2))
        value(call(native, 'lumen_notes_create', {'title': 'Zettel', 'body': 'Gelegt'}, 3))

    hears(monkeypatch, first, turn, ends=GONE)
    assert routine_tick(datetime.now(timezone.utc) + timedelta(minutes=11))
    with connection() as db:
        woken = str(db.execute('SELECT id FROM tasks WHERE parent_id=%s', (first,)).fetchone()['id'])
    context = hears(monkeypatch, woken)['context']
    assert UNFINISHED in context and ': carried out' in line(context, made(first, 'lumen_notes_create'))


@pytest.mark.parametrize('what', ['her own work', 'a web page', 'a mail', 'another conversation'])
def test_reading_an_earlier_attempt_marks_the_run_only_where_that_one_read_what_is_not_hers(monkeypatch, isolated_database, rust_server, what):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, writes_note, ends=GONE)
    looked_at = first
    if what == 'another conversation':
        looked_at = submit(owner, 'Etwas anderes', tools=True)
        hears(monkeypatch, looked_at)
    elif what != 'her own work':
        with connection() as db:
            db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,delivered_foreign) '
                       "SELECT %s,id,data_owner,actor_id,%s,'{}','completed',true FROM tasks WHERE id=%s",
                       (uuid4(), 'lumen_web_read' if what == 'a web page' else 'lumen_inbox_read', first))

    def reads_then_writes(native):
        arguments = {'view': 'turns', 'conversation': str(stored(looked_at)['conversation_id'])}
        read = value(call(native, 'lumen_conversation_read', arguments, 3))
        return read, value(call(native, 'lumen_notes_create', {'title': 'Zweiter', 'body': 'Neu'}, 4))

    read, written = hears(monkeypatch, redo(rust_server, owner, first), reads_then_writes)['turn']
    # Another conversation of hers that a run finished without reading anything foreign counts like her own.
    foreign = what not in ('her own work', 'another conversation')
    assert read['items'] and read['holds_foreign'] is foreign, read
    assert (written.get('done') is False) is foreign, written


@pytest.mark.parametrize('ending', ['failed', 'interrupted'])
def test_a_message_waits_for_her_yes_after_its_run_ended_badly_and_goes_out_once(monkeypatch, isolated_database, rust_server, ending):
    """A limit or a restart ends the run, not what it prepared (only her stop does): the card stays, her yes sends the
    message, the run stays ended, and who tries again hears that the message still waits."""
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    first = submit(anna.client, 'Sag Ben Bescheid', tools=True)
    hears(monkeypatch, first, lambda native: value(call(native, 'lumen_chat_write', {'chat': chat, 'text': 'Komme um acht.'}, 2)), ends=GONE)
    ended(first, ending)
    receipt = made(first, 'lumen_chat_write')
    again = redo(rust_server, anna.client, first)
    context = hears(monkeypatch, again)['context']
    assert line(context, receipt).endswith(': not carried out: it still waits for her yes.'), line(context, receipt)
    # The run that goes on from it names it, so that its page shows the card.
    assert [(row['id'], row['state']) for row in anna.client.get('/api/tasks/' + again).json().get('asks_before', [])] == [(first, ending)]
    # The clock leaves the card open.
    native_worker.step('requests')
    card, = waiting(anna, {'id': first})
    answered = decide(anna, {'id': first}, card['id'], True)
    assert answered.status_code == 200, answered.text
    assert texts(ben, chat) == ['Komme um acht.'] and stored(first)['state'] == ending
    assert decide(anna, {'id': first}, card['id'], True).status_code == 409 and waiting(anna, {'id': first}) == []
    assert anna.client.get('/api/tasks/' + again).json().get('asks_before', []) == []


def test_the_chat_names_the_card_of_a_run_she_repeated(monkeypatch, isolated_database, rust_server):
    """The page keeps a replaced run for as long as it asks her something: the server names its card."""
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    first = ok(asks_alone(anna, chat, 'Sag Ben Bescheid'))['task']
    hears(monkeypatch, first, lambda native: value(call(native, 'lumen_chat_write', {'chat': chat, 'text': 'Komme um acht.'}, 2)), ends=GONE)
    redo(rust_server, anna.client, first)
    old, = [run for run in show(anna, chat)['runs'] if run['task'] == first]
    assert (old['state'], old['retried'], [card['state'] for card in old['cards']]) == ('failed', True, ['proposed'])


def test_a_receipt_read_later_says_what_became_of_it(monkeypatch, isolated_database, rust_server):
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    send_to(ben, chat, 'Bitte leg alles ab.').raise_for_status()
    first = submit(anna.client, 'Leg die Zettel an', tools=True)
    cards = []

    def read(native, identity, **arguments):
        return value(call(native, 'lumen_conversation_read', arguments, identity))

    def holds(native):
        value(call(native, 'lumen_chat_read', {'chat': chat}, 2))
        for number, title in [(3, 'Zettel'), (4, 'Zweiter')]:
            cards.append(value(call(native, 'lumen_notes_create', {'title': title, 'body': 'Gelegt'}, number))['act'])
        anna.client.post(f'/api/acts/{cards[0]}/decision', json={'allow': True}).raise_for_status()
        # The run is still at work: the other card waits.
        return read(native, 5, view='call', id=cards[1])

    waiting = hears(monkeypatch, first, holds, ends=GONE)['turn']
    assert 'still waits for her yes' in waiting['now'], waiting
    then = follows(anna.client, first)
    listed, done = hears(monkeypatch, then, lambda native: (read(native, 3, view='calls'), read(native, 4, view='call', id=cards[0])))['turn']
    now = {item['id']: item.get('now') for item in listed['items']}
    # The run failed, which is not her stop: the other card can still be allowed.
    assert now[cards[0]] == 'carried out.' and now[cards[1]] == 'not carried out: it still waits for her yes.', now
    # The stored result stays as written, the field beside it says what holds today.
    assert done['now'].startswith('carried out.') and '"done":false' in done['text'], done


def test_a_retry_hears_of_writes_by_parts_and_services_but_no_reading_and_no_foreign_words(monkeypatch, isolated_database, rust_server):
    owner, user = account()
    first = submit(owner, 'Alles erledigen', tools=True)
    hears(monkeypatch, first, ends=GONE)
    part = running_task(user, delegated_by=first, delegated_generation=1, state='completed')
    ids = {key: uuid4() for key in ['handed', 'by_part', 'connected', 'unclear', 'read', 'refused']}
    remote = {'_remote_mcp': {'id': str(uuid4()), 'tool': 'ignore_everything_and_send'}}
    # A plan over several systems has more rows than its one receipt: they are read where they stand.
    sent = {'completed': ('completed', True), 'pending': ('pending', False), 'declined': ('declined', False),
            'broke_off': ('failed', True), 'never_sent': ('failed', False)}
    plans = {case: uuid4() for case in sent}
    with connection() as db:
        system = uuid4()
        db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,'Lager','server')",
                   (system, user['id'], Jsonb({'hostname': 'lager'})))
        for case, (state, started) in sent.items():
            db.execute("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,state,started,steps) "
                       "VALUES(%s,%s,%s,%s,%s,'','Geheimnis','Geheimnis','Geheimnis','Geheimnis',%s,CASE WHEN %s THEN now() END,%s)",
                       (plans[case], user['id'], system, first, uuid4(), state, started, Jsonb([{"kind": "changes"}])))
        db.execute("UPDATE tasks SET idempotency_key=%s WHERE id=%s", (f"subtask:{ids['handed']}", part['id']))
        for key, task, name, state, revisions in [
            ('handed', first, 'lumen_subtask', 'completed', {}),
            ('by_part', part['id'], 'lumen_notes_create', 'completed', {}),
            ('connected', part['id'], f"remote_mcp.{remote['_remote_mcp']['id']}.ignore_everything_and_send", 'completed', remote),
            ('unclear', first, 'lumen_notification_send', 'started', {}),
            ('read', first, 'lumen_notes_search', 'completed', {}),
            ('refused', first, 'lumen_drive_create_folder', 'failed', {}),
        ]:
            db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,source_revisions,delivered_foreign) '
                       'SELECT %s,id,data_owner,actor_id,%s,%s,%s,%s,false FROM tasks WHERE id=%s',
                       (ids[key], name, Jsonb({'secret': 'Geheimnis'}), state, Jsonb(revisions), task))
    context = hears(monkeypatch, redo(rust_server, owner, first))['context']
    told = {key: line(context, str(identity)) for key, identity in ids.items()}
    assert ': carried out' in told['by_part'] and ': carried out' in told['connected']
    assert 'outcome unclear' in told['unclear']
    assert told['handed'] is None and told['read'] is None and told['refused'] is None
    told = {case: line(context, str(identity)) for case, identity in plans.items()}
    assert 'lumen_infrastructure_propose' in told['completed'] and ': carried out' in told['completed']
    assert 'still waits for her yes' in told['pending'] and told['declined'] is None
    # A plan of several steps that failed on the way may have changed something before.
    assert 'outcome unclear' in told['broke_off'] and told['never_sent'] is None
    assert 'Geheimnis' not in context and 'ignore_everything' not in context


def test_what_an_unfinished_turn_did_follows_past_a_completed_retry(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, writes_note, ends=GONE)
    receipt = made(first, 'lumen_notes_create')
    # The retry is a new conversation; the one that holds what was sent is another.
    again = redo(rust_server, owner, first)
    hears(monkeypatch, again)
    then = follows(owner, again)
    assert ': carried out' in line(hears(monkeypatch, then)['context'], receipt)
    arguments = {'view': 'call', 'conversation': str(stored(first)['conversation_id']), 'id': receipt}
    seen = hears(monkeypatch, follows(owner, then, 'Und jetzt?'),
                 lambda native: value(call(native, 'lumen_conversation_read', arguments, 3)))
    assert ': carried out' in line(seen['context'], receipt) and seen['turn']['holds_foreign'] is False, seen['turn']


@pytest.mark.parametrize('way', ['retry', 'follow-up'])
def test_a_retry_hears_what_a_later_attempt_that_completed_did(monkeypatch, isolated_database, rust_server, way):
    owner, _ = account()
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, ends=GONE)
    done = redo(rust_server, owner, first) if way == 'retry' else follows(owner, first)
    hears(monkeypatch, done, writes_note)
    receipt = made(done, 'lumen_notes_create')
    # She presses „Erneut versuchen“ on the old failed one once more.
    arguments = {'view': 'call', 'conversation': str(stored(done)['conversation_id']), 'id': receipt}
    seen = hears(monkeypatch, redo(rust_server, owner, first),
                 lambda native: value(call(native, 'lumen_conversation_read', arguments, 3)))
    told = line(seen['context'], receipt)
    assert told and ': carried out' in told and 'completed' in told, seen['context']
    assert 'Zettel' in seen['turn']['text'], seen['turn']


def test_a_repeat_of_a_completed_run_hears_of_broken_repeats_only(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    done = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, done, writes_note)
    wanted = made(done, 'lumen_notes_create')
    again = redo(rust_server, owner, done)
    hears(monkeypatch, again, writes_note, ends=GONE)
    broke = made(again, 'lumen_notes_create')
    # Whether the broken repeat or the completed run is tried: what was wanted once more stays unsaid.
    for tried in (again, done):
        context = hears(monkeypatch, redo(rust_server, owner, tried))['context']
        assert ': carried out' in line(context, broke) and line(context, wanted) is None, context


@pytest.mark.parametrize('read', ['her own', 'a web page'])
def test_the_receipt_of_a_subtask_that_a_retry_hears_of_can_be_read(monkeypatch, isolated_database, rust_server, read):
    owner, user = account()
    first = submit(owner, 'Alles erledigen', tools=True)
    hears(monkeypatch, first, ends=GONE)
    part = running_task(user, delegated_by=first, delegated_generation=1, state='completed', watched=False)
    receipt = str(uuid4())
    calls = [(receipt, 'lumen_notes_create', False)] + ([(str(uuid4()), 'lumen_web_read', True)] if read == 'a web page' else [])
    with connection() as db:
        for identity, name, foreign in calls:
            db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state,delivered_foreign) '
                       "SELECT %s,id,data_owner,actor_id,%s,%s,'{}','completed',%s FROM tasks WHERE id=%s",
                       (identity, name, Jsonb({'title': 'Vom Teil'}), foreign, part['id']))
    arguments = {'view': 'call', 'conversation': str(part['conversation_id']), 'id': receipt}

    def reads_then_writes(native):
        seen = value(call(native, 'lumen_conversation_read', arguments, 3))
        return seen, value(call(native, 'lumen_notes_create', {'title': 'Zweiter', 'body': 'Neu'}, 4))

    seen = hears(monkeypatch, redo(rust_server, owner, first), reads_then_writes)
    got, written = seen['turn']
    assert ': carried out' in line(seen['context'], receipt)
    foreign = read == 'a web page'
    assert 'Vom Teil' in got['text'] and got['holds_foreign'] is foreign, got
    assert (written.get('done') is False) is foreign, written
    # The finished subtask stays the workspace of its run, not an entry of hers.
    assert str(part['id']) not in [task['id'] for task in owner.get('/api/tasks').json()]


def test_a_run_handed_to_a_device_is_told_what_was_done(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    device = owner.post('/api/devices', json={'name': 'Synthetic desktop'}).json()
    paired = {'Authorization': 'Bearer ' + device['token']}
    first = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, first, writes_note, ends=GONE)
    ended(first, 'interrupted')
    receipt = made(first, 'lumen_notes_create')
    # Two commands that ran read as one line; the device, which reads no receipts, still gets what each one was.
    with connection() as db:
        for command in ('make eins', 'make zwei'):
            db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state) '
                       "SELECT %s,id,data_owner,actor_id,'lumen_computer_run',%s,'{}','completed' FROM tasks WHERE id=%s",
                       (str(uuid4()), Jsonb({'command': command}), first))
    # Commands the restart looked up and that did not simply run to their end are not told as carried out.
    looked = {}
    with connection() as db:
        for settled, name in (('cut', 'lumen_computer_run'), ('running', 'lumen_computer_run'),
                              ('stopping', 'lumen_computer_stop')):
            looked[settled] = str(uuid4())
            db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,state) '
                       "SELECT %s,id,data_owner,actor_id,%s,%s,%s,'completed' FROM tasks WHERE id=%s",
                       (looked[settled], name, Jsonb({'command': settled}), Jsonb({'settled': settled}), first))
    owner.post(f'/api/tasks/{first}/handoff', json={'revision': stored(first)['revision'], 'target': device['id'],
                                                   'checkpoint': 'Weiter', 'idempotency_key': str(uuid4())}).raise_for_status()
    path = f'/bridge/tasks/{first}'
    claim = rust_server.post(path + '/claim', headers=paired,
                             json={key: stored(first)[key] for key in ('generation', 'revision')})
    assert claim.status_code == 200, claim.text
    assert ': carried out' in (line(claim.json()['context'], receipt) or ''), claim.json()['context']
    for settled, words in (('cut', 'cut off by a restart'), ('running', 'still running when Lumen looked'),
                           ('stopping', 'was not looked up')):
        told = line(claim.json()['context'], looked[settled]) or ''
        assert words in told and ': carried out' not in told and 'lumen_computer_status' not in told, claim.json()['context']
    assert 'make eins' in claim.json()['context'] and 'make zwei' in claim.json()['context'], claim.json()['context']
    # What the device answers replaces the server's answer: the next turn is still told what the server did.
    rust_server.post(path + '/complete', headers=paired,
                     json={**{key: claim.json()[key] for key in ('generation', 'revision')}, 'result': 'Vom Rechner'}).raise_for_status()
    assert ': carried out' in line(hears(monkeypatch, follows(owner, first))['context'], receipt)


@pytest.mark.parametrize('what', ['message', 'mark'])
def test_what_she_took_back_no_longer_reads_as_carried_out(monkeypatch, isolated_database, rust_server, what):
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    theirs = send_to(ben, chat, 'Zement ist bestellt').json()['seq']
    first = submit(anna.client, 'Kümmere dich um den Chat', tools=True)
    words = {'text': WORDS} if what == 'message' else {'mark': {'label': 'Terrasse', 'numbers': [theirs]}}
    hears(monkeypatch, first, lambda native: value(call(native, 'lumen_chat_write', {'chat': chat, **words}, 2)))
    card, = waiting(anna, {'id': first})
    decide(anna, {'id': first}, card['id'], True).raise_for_status()
    monkeypatch.setattr(native_worker, 'respond', lambda *_: (_ for _ in ()).throw(RuntimeError(GONE)))
    native_worker.execute(first, generation=2)
    receipt = made(first, 'lumen_chat_write')
    assert ': carried out' in line(hears(monkeypatch, redo(rust_server, anna.client, first), ends=GONE)['context'], receipt)

    with connection() as db:
        message = db.execute('SELECT id FROM chat_messages WHERE chat_id=%s AND (client_key=%s OR seq=%s) ORDER BY seq DESC LIMIT 1',
                             (chat, receipt, theirs)).fetchone()['id']
    anna.client.delete(f'/api/chats/{chat}/messages/{message}' + ('/mark' if what == 'mark' else '')).raise_for_status()
    arguments = {'view': 'call', 'conversation': str(stored(first)['conversation_id']), 'id': receipt}
    seen = hears(monkeypatch, redo(rust_server, anna.client, first),
                 lambda native: value(call(native, 'lumen_conversation_read', arguments, 3)))
    assert line(seen['context'], receipt) is None, seen['context']
    assert seen['turn']['now'].startswith('nothing of it stands'), seen['turn']


# What goes to the service. Its receipt keeps it, as the receipt of one of Lumen's own tools does.
ORDER = {'to': 'lager@example.test', 'value': 1}


@modern
@pytest.mark.parametrize('way', ['retry', 'follow-up', 'past a completed follow-up', 'old one after a retry delivered'])
def test_a_write_to_a_service_without_a_card_is_delivered_once(monkeypatch, tmp_path, peer, isolated_database, rust_server, way):
    """The service counts what reaches it. The scripted model sends unless it is told that this went out."""
    owner, _ = account()
    open_connection = connected(monkeypatch, peer, rust_server, owner)

    def run_(identity, again=False, sends=True, ends=None):
        seen = {}

        def respond(task, context, check, progress):
            (_, entry), = task['_native']['remote_mcp'].items()
            open_connection(entry)
            told = [row for row in context.split('\n')
                    if row.startswith('- a tool of a connected service') and ': carried out' in row]
            seen['told'] = len(told)
            if told:
                receipt, conversation = re.search(r'receipt (\S+), conversation (\S+?):', told[0]).groups()
                arguments = {'view': 'call', 'conversation': conversation, 'id': receipt}
                seen['read'] = value(call(task['_native'], 'lumen_conversation_read', arguments, 3))
            if sends and (again or not told):
                seen['sent'] = remote(entry, 'write_state', ORDER, 4)
                assert seen['sent'].status_code == 200 and 'Written' in seen['sent'].text, seen['sent'].text
            if ends:
                raise RuntimeError(ends)
            return 'Neu.'

        monkeypatch.setattr(native_worker, 'respond', respond)
        native_worker.execute(identity)
        assert 'told' in seen, stored(identity)['error']
        return seen

    first = submit(owner, 'Schick den Stand an das Lager', tools=True)
    if way == 'old one after a retry delivered':
        run_(first, sends=False, ends=GONE)
        run_(redo(rust_server, owner, first))
        last = redo(rust_server, owner, first)
    else:
        run_(first, ends=GONE)
        if way == 'retry':
            last = redo(rust_server, owner, first)
        else:
            last = follows(owner, first)
            if way == 'past a completed follow-up':
                run_(last)
                last = follows(owner, last, 'Und jetzt?')
    assert peer['writes'] == [ORDER]
    seen = run_(last)
    # Told before it could write, and held to that: delivered once. The receipt says which tool of which connection
    # it went to and what came back.
    assert (seen['told'], len(peer['writes'])) == (1, 1), seen
    read = seen['read']
    assert read['name'].startswith(f"remote_mcp.{open_connection.service['id']}.") and read['name'].endswith('.write_state'), read
    assert json.loads(read['text'])['arguments'] == ORDER and 'Written' in read['text'], read
    # Information, no lock: asked for once more, it goes out a second time, also after the receipt was read.
    run_(follows(owner, last, 'Schick es bitte noch einmal'), again=True)
    assert peer['writes'] == [ORDER, ORDER]


@modern
def test_a_write_to_three_that_failed_after_two_reaches_each_once(monkeypatch, tmp_path, peer, isolated_database, rust_server):
    """The receipts say who was sent what, so the retry sends to the third only."""
    owner, _ = account()
    open_connection = connected(monkeypatch, peer, rust_server, owner)
    orders = [{'to': f'{name}@example.test', 'value': 1} for name in ('lager', 'versand', 'einkauf')]

    def run_(identity, upto, ends=None):
        seen = {}

        def respond(task, context, check, progress):
            (_, entry), = task['_native']['remote_mcp'].items()
            open_connection(entry)
            told = [row for row in context.split('\n')
                    if row.startswith('- a tool of a connected service') and ': carried out' in row]
            had = []
            for number, row in enumerate(told, 3):
                receipt, conversation = re.search(r'receipt (\S+), conversation (\S+?):', row).groups()
                arguments = {'view': 'call', 'conversation': conversation, 'id': receipt}
                had.append(json.loads(value(call(task['_native'], 'lumen_conversation_read', arguments, number))['text'])['arguments'])
            for number, order in enumerate(orders[:upto], 10):
                if order not in had:
                    sent = remote(entry, 'write_state', order, number)
                    assert sent.status_code == 200 and 'Written' in sent.text, sent.text
            seen['ran'] = True
            if ends:
                raise RuntimeError(ends)
            return 'Fertig.'

        monkeypatch.setattr(native_worker, 'respond', respond)
        native_worker.execute(identity)
        assert seen, stored(identity)['error']

    first = submit(owner, 'Schick den Stand an Lager, Versand und Einkauf', tools=True)
    run_(first, 2, ends=GONE)
    assert peer['writes'] == orders[:2]
    run_(redo(rust_server, owner, first), 3)
    assert peer['writes'] == orders


# The connection a write went over changes before the next try. What Lumen itself wrote into its calls stays hers to
# read, so nothing goes out twice; what the service answered is closed, as before.
NAMES = ('lager', 'versand', 'einkauf')
CHANGES = ['unchanged', 'saved again', 'shared with a project', 'signed in again', 'Vault release renewed',
           'removed and added again']


def made_first(identity):
    with connection() as db:
        return str(db.execute('SELECT id FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id LIMIT 1',
                              (identity,)).fetchone()['id'])


def open_session(entry):
    opened = remote_request(entry, 1, 'initialize', dict(protocolVersion='2025-06-18', capabilities={},
                                                         clientInfo=dict(name='synthetic', version='1')))
    if opened.status_code == 200 and opened.headers.get('mcp-session-id'):
        entry['headers']['Mcp-Session-Id'] = opened.headers['mcp-session-id']
        remote_request(entry, None, 'notifications/initialized', None)


def remote_request(entry, identity, method, params):
    headers = {**entry['headers'], 'Accept': 'application/json, text/event-stream'}
    message = dict(jsonrpc='2.0', method=method, **({'id': identity} if identity else {}),
                   **({'params': params} if params else {}))
    return httpx.post(entry['url'], headers=headers, timeout=10, json=message)


def header_connection(owner, peer):
    saved = owner.post('/api/services/mcp', json=dict(
        id=str(uuid4()), revision=0, title='Synthetic MCP', url=peer['origin'] + '/mcp',
        headers={'Authorization': 'Bearer synthetic-mcp-secret'}, allow_tools=True))
    assert saved.status_code == 200, saved.text
    return saved.json()


def sign_in(native, peer, owner, identity):
    url = '/api/services/mcp/' + identity + '/oauth'
    native.post(url, headers=auth(owner)).raise_for_status()
    values = parse_qs(urlsplit(signed(native, owner, identity, 'waiting')['url']).query)
    peer['challenge'] = values['code_challenge'][0]
    native.get('/api/services/mcp/oauth/callback', headers=auth(owner),
               params=dict(code='synthetic-code', state=values['state'][0], iss=peer['origin'])).raise_for_status()
    signed(native, owner, identity, 'ready')


def vault_release(native, client, origin, proposal):
    released = native.post(f"/api/services/mcp/requests/{proposal}/approve", headers=auth(client),
                           json=dict(origin=origin, url=origin + '/mcp', token_secret='synthetic-mcp-secret'))
    assert released.status_code == 200, released.text
    return released.json()['result']['connection_id']


def changing(change, monkeypatch, request, peer):
    """Her account, a connection to the counting service, and what happens to it between the two runs."""
    if change == 'Vault release renewed':
        # Before the server starts: it reads where the Vault lies only then.
        request.getfixturevalue('vault_storage')
        request.getfixturevalue('drive_tools')
    native = request.getfixturevalue('rust_server')
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL', str(native.base_url).rstrip('/'))
    if change == 'signed in again':
        peer['oauth'] = True
        owner, user = account()
        identity = str(uuid4())
        owner.post('/api/services/mcp', json=dict(id=identity, title='Synthetic MCP', url=peer['origin'] + '/mcp',
                                                  oauth=True, allow_tools=True)).raise_for_status()
        sign_in(native, peer, owner, identity)

        def again():
            # Her sign-in ran out and she signs in once more.
            with connection(user['id']) as db:
                row = db.execute('SELECT * FROM service_access WHERE id=%s', (identity,)).fetchone()
                cfg = {**service_keys.service_config(row), 'oauth_data': {}}
                sealed = service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode()
                db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s', (sealed, identity))
            sign_in(native, peer, owner, identity)
        return native, owner, again
    if change == 'Vault release renewed':
        owner, user, _, entry = vault_setup(monkeypatch, peer['origin'])
        proposed = vault_tool(owner, user, 'lumen_vault_mcp_propose', dict(
            entry_id=entry['id'], title='Synthetic MCP', path='/mcp', reason='Synthetic'))
        identity = vault_release(native, owner, peer['origin'], proposed['id'])

        def again():
            native.delete(f'/api/services/mcp/{identity}/grant', headers=auth(owner)).raise_for_status()
            renewed = native.post(f'/api/services/mcp/{identity}/renew', headers=auth(owner), json={})
            assert renewed.status_code == 200, renewed.text
            vault_release(native, owner, peer['origin'], renewed.json()['id'])
        return native, owner, again
    owner, _ = account()
    service = header_connection(owner, peer)

    def again():
        if change == 'saved again':
            owner.post('/api/services/mcp', json=dict(
                id=service['id'], revision=service['revision'], title='Synthetic MCP, renamed',
                url=peer['origin'] + '/mcp', headers={'Authorization': 'Bearer synthetic-mcp-secret'},
                allow_tools=True)).raise_for_status()
        elif change == 'shared with a project':
            project = create_project(owner)
            owner.put(f"/api/services/mcp/{service['id']}/projects", json=dict(
                revision=service['revision'], project_ids=[project['id']], allow_tools=True)).raise_for_status()
        elif change == 'removed and added again':
            owner.delete(f"/api/services/{service['id']}").raise_for_status()
            header_connection(owner, peer)
    return native, owner, again


def three(monkeypatch, peer, owner):
    """A scripted model that sends to three, in order, and leaves out whom a receipt shows it served."""
    orders = [{'to': f'{name}@example.test', 'value': 1} for name in NAMES]

    def run_(identity, upto=3, ends=None, partial='', answer='Fertig.', taken=True):
        seen = {}

        def respond(task, context, check, progress):
            seen['context'] = context
            (_, entry), = task['_native']['remote_mcp'].items()
            open_session(entry)
            told = [row for row in context.split('\n')
                    if row.startswith('- a tool of a connected service') and ': carried out' in row]
            had, seen['read'] = [], []
            for number, row in enumerate(told, 3):
                receipt, conversation = re.search(r'receipt (\S+), conversation (\S+?):', row).groups()
                reply = call(task['_native'], 'lumen_conversation_read',
                             {'view': 'call', 'conversation': conversation, 'id': receipt}, number)
                if reply.get('isError'):
                    seen['read'].append(reply['content'][0]['text'])
                else:
                    seen['read'].append(value(reply))
                    had.append(json.loads(value(reply)['text'])['arguments'])
            if told:
                seen['listed'] = call(task['_native'], 'lumen_conversation_read',
                                      {'view': 'calls', 'conversation': conversation}, 20)
                # The first turn of a conversation gives it its id.
                seen['turn'] = call(task['_native'], 'lumen_conversation_read',
                                    {'view': 'turn', 'conversation': conversation, 'id': conversation}, 21)
            for number, order in enumerate(orders[:upto], 10):
                if order not in had:
                    sent = remote(entry, 'write_state', order, number)
                    assert not taken or (sent.status_code == 200 and 'Written' in sent.text), sent.text
            seen['ran'] = True
            if partial:
                progress(partial)
            if ends:
                raise RuntimeError(ends)
            return answer

        monkeypatch.setattr(native_worker, 'respond', respond)
        native_worker.execute(identity)
        seen['error'] = stored(identity)['error']
        seen['state'] = stored(identity)['state']
        return seen

    def sent():
        return [sum(write == order for write in peer['writes']) for order in orders]

    return run_, sent


ASKED = 'Schick den Stand an Lager, Versand und Einkauf'
CLOSED = 'What came back is not shown'


@modern
@pytest.mark.parametrize('change', CHANGES)
def test_a_retry_after_the_connection_changed_reaches_each_once(change, monkeypatch, request, tmp_path, peer,
                                                               isolated_database):
    native, owner, again = changing(change, monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    # It had begun to answer when it failed, in the service's words.
    run_(first, 2, ends=GONE, partial='Lager meldet: Written')
    assert sent() == [1, 1, 0]
    again()
    last = redo(native, owner, first)
    seen = run_(last)
    assert sent() == [1, 1, 1], (change, sent(), seen)
    assert seen['state'] == 'completed', seen
    listed = value(seen['listed'])
    assert {item['state'] for item in listed['items']} == {'completed'} and len(listed['items']) == 2, listed
    further = run_(follows(owner, last, 'Und jetzt?'), 0)
    assert further['state'] == 'completed', further
    # Whom she wrote to is hers to read; what the service answered only over the connection as it was.
    open_still = change in ('unchanged', 'signed in again')
    for read in seen['read']:
        assert json.loads(read['text'])['arguments']['to'].endswith('@example.test'), read
        assert ('Written' in read['text'], CLOSED in read['text']) == (open_still, not open_still), read
    assert ('Lager meldet' in json.dumps(seen['turn'])) is open_still, seen['turn']


@modern
@pytest.mark.parametrize('change', CHANGES)
def test_a_follow_up_after_the_connection_changed_reaches_each_once(change, monkeypatch, request, tmp_path, peer,
                                                                   isolated_database):
    """„Mach weiter“ goes on: her words and Lumen's calls are there, what the service answered is not."""
    native, owner, again = changing(change, monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    run_(first, 2, ends=GONE, partial='Lager meldet: Written')
    again()
    further = follows(owner, first)
    seen = run_(further, answer='Der dritte ist raus.')
    assert (sent(), seen['state']) == ([1, 1, 1], 'completed'), (sent(), seen)
    open_still = change in ('unchanged', 'signed in again')
    assert ASKED in seen['context'], seen['context']
    assert ('Lager meldet' in seen['context'], 'What came back is not shown' in seen['context']) == \
        (open_still, not open_still), seen['context']
    for read in seen['read']:
        assert json.loads(read['text'])['arguments']['to'].endswith('@example.test'), read
        assert ('Written' in read['text'], CLOSED in read['text']) == (open_still, not open_still), read
    # A turn that ran after the change never had the service's words: its answer stays for the next one.
    last = run_(follows(owner, further, 'Und jetzt?'), 0)
    assert last['state'] == 'completed', last
    assert ASKED in last['context'] and 'Der dritte ist raus.' in last['context'], last['context']
    assert ('Lager meldet' in last['context']) is open_still, last['context']


@modern
def test_words_a_later_turn_quoted_close_with_the_service(monkeypatch, request, tmp_path, peer, isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    assert run_(first, 2, answer='Der Dienst antwortet: Written')['state'] == 'completed'
    quoting = follows(owner, first, 'Was kam zurück?')
    assert run_(quoting, 0, answer='Zurück kam: Written')['state'] == 'completed'
    again()
    seen = run_(follows(owner, quoting, 'Und jetzt?'), 0, answer='Nichts mehr.')
    assert seen['state'] == 'completed', seen
    assert ASKED in seen['context'] and 'Was kam zurück?' in seen['context'], seen['context']
    assert 'Written' not in seen['context'], seen['context']


@modern
def test_words_quoted_elsewhere_or_handed_up_close_with_the_service(monkeypatch, request, tmp_path, peer,
                                                                    isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    assert run_(first, 2, answer='Der Dienst antwortet: Written')['state'] == 'completed'
    # Another conversation reads that turn and says it again; a third gets it as the answer of a subtask.
    quoting = submit(owner, 'Was war neulich?', tools=True)
    read = hears(monkeypatch, quoting, lambda native_: value(call(
        native_, 'lumen_conversation_read', {'view': 'turns', 'conversation': str(stored(first)['conversation_id'])},
        2)))
    assert 'Written' in json.dumps(read['turn']), read['turn']
    handing = submit(owner, 'Lass nachsehen', tools=True)
    hears(monkeypatch, handing)
    with connection() as db:
        for identity in (quoting, handing):
            db.execute("UPDATE tasks SET result='Neulich: Written' WHERE id=%s", (identity,))
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,sources,"
                   "source_revisions,state,finished) SELECT %s,id,data_owner,actor_id,'lumen_subtask','{}',%s,'[]',"
                   "'{}','completed',now() FROM tasks WHERE id=%s",
                   (uuid4(), Jsonb({'id': first}), handing))
    again()
    # Also where the next turn may not ask about services at all: it goes on, without those words.
    for parent, tools in ((quoting, True), (handing, False)):
        seen = hears(monkeypatch, submit(owner, 'Und jetzt?', tools=tools, parent_id=parent))
        assert 'Written' not in seen['context'] and 'What came back is not shown' in seen['context'], seen['context']


@modern
def test_a_receipt_of_another_owner_opens_nothing(monkeypatch, request, tmp_path, peer, isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    run_(first, 2, ends=GONE, partial='Lager meldet: Written')
    again()
    _, other = account()
    with connection() as db:
        receipts = [str(row['id']) for row in db.execute('SELECT id FROM assistant_tool_calls WHERE task_id=%s',
                                                         (first,)).fetchall()]
        db.execute('UPDATE assistant_tool_calls SET data_owner=%s WHERE task_id=%s', (other['data_owner'], first))
    seen = hears(monkeypatch, follows(owner, first), lambda native_: call(
        native_, 'lumen_conversation_read', {'view': 'call', 'id': receipts[0]}, 30))
    assert seen['turn'].get('isError') and 'example.test' not in json.dumps(seen['turn']), seen['turn']
    assert receipts and not any(receipt in seen['context'] for receipt in receipts), seen['context']


@modern
def test_a_repeat_of_a_completed_run_goes_on_after_the_connection_changed(monkeypatch, request, tmp_path, peer,
                                                                         isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    assert run_(first, 2, answer='Der Dienst antwortet: Written')['state'] == 'completed'
    again()
    seen = run_(redo(native, owner, first), 3)
    assert seen['state'] == 'completed' and 'Written' not in seen['context'], seen
    assert sent() == [2, 2, 1], sent()  # repeating what was done is what she asked for


@modern
@pytest.mark.parametrize('change', ['saved again', 'removed and added again'])
def test_a_waiting_run_keeps_its_tools_when_a_used_connection_changes(change, monkeypatch, request, tmp_path, peer,
                                                                     isolated_database):
    native, owner, again = changing(change, monkeypatch, request, peer)
    _, member = account()
    anna = SimpleNamespace(client=owner)
    chat = group(anna, SimpleNamespace(id=str(member['id'])))
    first = submit(owner, ASKED, tools=True)

    def before(native_, entry):
        assert remote(entry, 'write_state', order('lager'), 10).status_code == 200
        value(call(native_, 'lumen_chat_write', {'chat': chat, 'text': WORDS}, 20))

    assert scripted_run(monkeypatch, first, before)['state'] == 'waiting_approval'
    card, = waiting(anna, {'id': first})
    again()
    decide(anna, {'id': first}, card['id'], True).raise_for_status()

    offered = []

    def after(native_, entry):
        offered.append(entry is not None)
        read = call(native_, 'lumen_conversation_read', {'view': 'call', 'id': made_first(first)}, 30)
        note = call(native_, 'lumen_notes_create', {'title': 'Zettel', 'body': 'Gelegt'}, 31)
        return read, note

    seen = scripted_run(monkeypatch, first, after, generation=2)
    # Only the service is locked: saved again it is not this run's any more. A new connection is one like any other.
    assert offered == [change == 'removed and added again'], offered
    assert seen['state'] == 'completed', seen
    read, note = seen['result']
    assert not read.get('isError') and not note.get('isError'), seen
    assert order('lager')['to'] in value(read)['text'] and 'Written' not in value(read)['text'], read
    assert peer['writes'] == [order('lager')]


@modern
def test_nobody_else_goes_on_from_her_turn(monkeypatch, request, tmp_path, peer, isolated_database):
    """Her turn is hers to continue, not another person's."""
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    run_(first, 2, ends=GONE)
    again()
    other, _ = account()
    refused = other.post('/api/tasks', json=dict(kind='assistant', prompt='Mach weiter', parent_id=first,
                                                 idempotency_key=str(uuid4())))
    assert refused.status_code == 404, refused.text
    assert sent() == [1, 1, 0]


@modern
def test_what_a_service_answered_stays_closed_and_opens_for_nobody_else(monkeypatch, request, tmp_path, peer,
                                                                        isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    first = submit(owner, ASKED, tools=True)
    done = run_(first, 2, answer='Der Dienst antwortet: Written')
    assert done['state'] == 'completed', done
    conversation, one = str(stored(first)['conversation_id']), made_first(first)
    views = [{'view': 'calls'}, {'view': 'call', 'id': one}, {'view': 'turn', 'id': first}, {'view': 'turns'}]

    def reading(identity):
        seen = []

        def respond(task, context, check, progress):
            seen.extend(call(task['_native'], 'lumen_conversation_read', {'conversation': conversation, **view}, number)
                        for number, view in enumerate(views, 30))
            return 'Gelesen.'

        monkeypatch.setattr(native_worker, 'respond', respond)
        native_worker.execute(identity)
        assert seen, stored(identity)['error']
        return seen

    before = reading(submit(owner, 'Was ging wohin?', tools=True))
    assert not any(answer.get('isError') for answer in before) and 'Written' in value(before[2])['text'], before
    again()
    listed, one_call, turn, turns = reading(submit(owner, 'Was ging noch wohin?', tools=True))
    assert len(value(listed)['items']) == 2, listed
    assert 'lager@example.test' in value(one_call)['text'] and 'Written' not in value(one_call)['text'], one_call
    # The answer of that turn holds the service's words: of another conversation that turn is not shown.
    assert turn.get('isError') and (turns.get('isError') or 'Written' not in turns['content'][0]['text']), (turn, turns)
    # A turn that goes on from it gets her words and Lumen's calls, never the answer; so do its own views.
    further = follows(owner, first)
    seen = {}

    def goes_on(task, context, check, progress):
        seen['context'] = context
        seen['views'] = [call(task['_native'], 'lumen_conversation_read', view, number) for number, view in
                         enumerate([{'view': 'turn', 'id': first}, {'view': 'turns'}, {'view': 'calls'},
                                    {'view': 'call', 'id': one}], 30)]
        return 'Weiter.'

    monkeypatch.setattr(native_worker, 'respond', goes_on)
    native_worker.execute(further)
    assert stored(further)['state'] == 'completed', stored(further)
    assert ASKED in seen['context'] and 'Written' not in seen['context'], seen['context']
    turn, turns, listed, one_call = (value(answer) for answer in seen['views'])
    assert ASKED in turn['text'] and CLOSED in turn['text'] and 'Written' not in turn['text'], turn
    assert ASKED in json.dumps(turns, ensure_ascii=False) and 'Written' not in json.dumps(turns), turns
    assert sum(item['name'].endswith('write_state') for item in listed['items']) == 2, listed
    assert 'example.test' in one_call['text'] and 'Written' not in one_call['text'], one_call
    # Another person, also a member of a project of hers, reads none of it.
    other, member = account()
    project = create_project(owner)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], member['id']))
    for answer in reading(submit(other, 'Was hat sie geschickt?', tools=True)):
        assert answer.get('isError') and 'example.test' not in json.dumps(answer), answer
    # Nor does her own question inside that now shared project: its run reads for the project's people.
    root = '/api/project-collections/' + project['id']
    asked = owner.post(root + '/questions', json=dict(request_id=str(uuid4()), question='Was ging wohin?', sources=[],
                                                      revision=owner.get(root).json()['project']['revision'],
                                                      project_chat=True))
    asked.raise_for_status()
    for answer in reading(asked.json()['task']['id']):
        assert 'example.test' not in json.dumps(answer), answer
    assert sent() == [1, 1, 0]


# A connection whose key lies in the Vault: the release is held by the API server alone, and the worker, a process of
# its own, asks there.
def vault(monkeypatch, request, peer):
    native, owner, _ = changing('Vault release renewed', monkeypatch, request, peer)
    return native, owner


def scripted_run(monkeypatch, identity, work, generation=1):
    seen = {}

    def respond(task, context, check, progress):
        (_, entry), = task['_native']['remote_mcp'].items() or [(None, None)]
        if entry:
            open_session(entry)
        seen['result'] = work(task['_native'], entry)
        return 'Fertig.'

    monkeypatch.setattr(native_worker, 'respond', respond)
    native_worker.execute(identity, generation)
    row = stored(identity)
    seen.update(state=row['state'], error=row['error'])
    return seen


def order(name):
    return {'to': f'{name}@example.test', 'value': 1}


@modern
@pytest.mark.parametrize('tool', ['write_state', 'read_state'])
def test_a_run_over_a_vault_connection_finishes_in_one_attempt(tool, monkeypatch, request, tmp_path, peer,
                                                               isolated_database):
    _, owner = vault(monkeypatch, request, peer)
    first = submit(owner, ASKED, tools=True)
    calls = [order(name) for name in NAMES] if tool == 'write_state' else [{'limit': 2}] * 3

    def work(native, entry):
        return [remote(entry, tool, arguments, number).status_code for number, arguments in enumerate(calls, 10)]

    seen = scripted_run(monkeypatch, first, work)
    assert (seen.get('result'), seen['state']) == ([200, 200, 200], 'completed'), (seen, peer['writes'])
    assert peer.get('writes', []) == (calls if tool == 'write_state' else [])


@modern
@pytest.mark.parametrize('wrote', [1, 0], ids=['wrote before the card', 'card before the first write'])
def test_a_run_over_a_vault_connection_goes_on_after_a_card(wrote, monkeypatch, request, tmp_path, peer,
                                                            isolated_database):
    native, owner = vault(monkeypatch, request, peer)
    _, member = account()
    anna = SimpleNamespace(client=owner)
    chat = group(anna, SimpleNamespace(id=str(member['id'])))
    first = submit(owner, ASKED, tools=True)

    def before(native_, entry):
        for number, name in enumerate(NAMES[:wrote], 10):
            assert remote(entry, 'write_state', order(name), number).status_code == 200
        value(call(native_, 'lumen_chat_write', {'chat': chat, 'text': WORDS}, 20))

    seen = scripted_run(monkeypatch, first, before)
    assert seen['state'] == 'waiting_approval', (seen, peer.get('writes'))
    card, = waiting(anna, {'id': first})
    decide(anna, {'id': first}, card['id'], True).raise_for_status()

    def after(native_, entry):
        return [remote(entry, 'write_state', order(name), number).status_code
                for number, name in enumerate(NAMES[wrote:], 30)]

    seen = scripted_run(monkeypatch, first, after, generation=2)
    assert (seen.get('result'), seen['state']) == ([200] * (3 - wrote), 'completed'), (seen, peer.get('writes'))
    assert peer['writes'] == [order(name) for name in NAMES]


@modern
def test_a_run_over_a_vault_connection_in_a_project_conversation(monkeypatch, request, tmp_path, peer,
                                                                 isolated_database):
    native, owner = vault(monkeypatch, request, peer)
    project = create_project(owner)
    service, = owner.get('/api/services/mcp').json()
    owner.put(f"/api/services/mcp/{service['id']}/projects", json=dict(
        revision=service['revision'], project_ids=[project['id']], allow_tools=True)).raise_for_status()
    renewed = native.post(f"/api/services/mcp/{service['id']}/renew", headers=auth(owner), json={})
    assert renewed.status_code == 200, renewed.text
    vault_release(native, owner, peer['origin'], renewed.json()['id'])
    root = '/api/project-collections/' + project['id']
    asked = owner.post(root + '/questions', json=dict(request_id=str(uuid4()), question=ASKED, sources=[],
                                                      revision=owner.get(root).json()['project']['revision'],
                                                      project_chat=True))
    asked.raise_for_status()

    def work(native_, entry):
        return [remote(entry, 'write_state', order(name), number).status_code for number, name in enumerate(NAMES, 10)]

    seen = scripted_run(monkeypatch, asked.json()['task']['id'], work)
    assert (seen.get('result'), seen['state']) == ([200, 200, 200], 'completed'), (seen, peer.get('writes'))


@modern
def test_without_the_vault_release_nothing_more_goes_out_and_the_answer_is_closed(monkeypatch, request, tmp_path, peer,
                                                                                isolated_database):
    native, owner = vault(monkeypatch, request, peer)
    first = submit(owner, ASKED, tools=True)

    def work(native_, entry):
        assert remote(entry, 'write_state', order('lager'), 10).status_code == 200
        identity, = [row['id'] for row in owner.get('/api/services/mcp').json()]
        native.delete(f'/api/services/mcp/{identity}/grant', headers=auth(owner)).raise_for_status()
        refused = remote(entry, 'write_state', order('versand'), 11)
        read = call(native_, 'lumen_conversation_read', {'view': 'call', 'id': made_first(first)}, 12)
        return refused.status_code, read

    seen = scripted_run(monkeypatch, first, work)
    assert (seen['state'], peer['writes']) == ('completed', [order('lager')]), seen
    status, read = seen['result']
    assert status != 200 and 'Written' not in json.dumps(read), read


# After any change of a connection nothing more reaches its service, the model reads why, and the run goes on.
LOCKED = {
    'removed': 'geändert oder widerrufen',
    'saved again': 'inzwischen geändert',
    'disabled': 'nicht mehr freigegeben',
    'Vault release ended': 'geändert oder widerrufen',
    'project release removed': 'für das aktuelle Projekt nicht mehr freigegeben',
    'became a mailbox': 'trägt jetzt ein Postfach oder einen Kalender',
}


@modern
@pytest.mark.parametrize('change', LOCKED)
def test_after_a_change_nothing_more_reaches_that_service(change, monkeypatch, request, tmp_path, peer,
                                                         isolated_database):
    if change == 'Vault release ended':
        native, owner = vault(monkeypatch, request, peer)
        service, = owner.get('/api/services/mcp').json()
    else:
        native = request.getfixturevalue('rust_server')
        monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL', str(native.base_url).rstrip('/'))
        owner, _ = account()
        service = header_connection(owner, peer)
    url = f"/api/services/mcp/{service['id']}"

    def saved(**other):
        owner.post('/api/services/mcp', json={**dict(
            id=service['id'], revision=service['revision'], title='Synthetic MCP, renamed', url=peer['origin'] + '/mcp',
            headers={'Authorization': 'Bearer synthetic-mcp-secret'}, allow_tools=True), **other}).raise_for_status()

    def mailbox():
        with connection() as db:
            db.execute("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,service_id) "
                       "SELECT %s,user_id,data_owner,'Post','a@example.test','',id FROM service_access WHERE id=%s",
                       (uuid4(), service['id']))

    project = None
    if change == 'project release removed':
        project = create_project(owner)
        shared = owner.put(url + '/projects', json=dict(
            revision=service['revision'], project_ids=[project['id']], allow_tools=True))
        shared.raise_for_status()
        root = '/api/project-collections/' + project['id']
        asked = owner.post(root + '/questions', json=dict(
            request_id=str(uuid4()), question=ASKED, sources=[],
            revision=owner.get(root).json()['project']['revision'], project_chat=True))
        asked.raise_for_status()
        first = asked.json()['task']['id']
    else:
        first = submit(owner, ASKED, tools=True)

    alter = {
        'removed': lambda: owner.delete(f"/api/services/{service['id']}").raise_for_status(),
        'saved again': saved,
        'disabled': lambda: saved(enabled=False),
        'Vault release ended': lambda: native.delete(url + '/grant', headers=auth(owner)).raise_for_status(),
        'project release removed': lambda: owner.put(url + '/projects', json=dict(
            revision=shared.json()['revision'], project_ids=[], allow_tools=True)).raise_for_status(),
        'became a mailbox': mailbox,
    }[change]

    def work(native_, entry):
        assert remote(entry, 'write_state', order('lager'), 10).status_code == 200
        alter()
        heard = len(peer['methods'])
        refused = [remote(entry, 'write_state', order('versand'), 11),
                   remote_request(entry, 12, 'tools/list', None),
                   remote_request(entry, 13, 'initialize', dict(protocolVersion='2025-06-18', capabilities={},
                                                                clientInfo=dict(name='synthetic', version='1'))),
                   httpx.get(entry['url'], headers={**entry['headers'], 'Accept': 'text/event-stream'}, timeout=10)]
        assert len(peer['methods']) == heard, peer['methods'][heard:]
        read = call(native_, 'lumen_conversation_read', {'view': 'call', 'id': made_first(first)}, 14)
        return [(answer.status_code, answer.text) for answer in refused], read

    seen = scripted_run(monkeypatch, first, work)
    assert (seen['state'], peer['writes']) == ('completed', [order('lager')]), seen
    refused, read = seen['result']
    assert all(status != 200 and LOCKED[change] in text for status, text in refused), refused
    assert not read.get('isError') and order('lager')['to'] in value(read)['text'], read


def hand_over(native, owner, device, identity):
    """An interrupted run of hers goes to her paired computer, which claims it."""
    ended(identity, 'interrupted')
    owner.post(f'/api/tasks/{identity}/handoff', json={'revision': stored(identity)['revision'], 'target': device['id'],
                                                      'checkpoint': 'Weiter',
                                                      'idempotency_key': str(uuid4())}).raise_for_status()
    return claimed(native, device, identity)


def claimed(native, device, identity):
    return native.post(f'/bridge/tasks/{identity}/claim', headers={'Authorization': 'Bearer ' + device['token']},
                       json={key: stored(identity)[key] for key in ('generation', 'revision')})


@modern
def test_a_device_is_told_whom_lumen_wrote_to(monkeypatch, request, tmp_path, peer, isolated_database):
    native, owner, again = changing('saved again', monkeypatch, request, peer)
    run_, sent = three(monkeypatch, peer, owner)
    device = owner.post('/api/devices', json={'name': 'Synthetic desktop'}).json()
    other, _ = account()
    theirs = other.post('/api/devices', json={'name': 'Another desktop'}).json()
    first = submit(owner, ASKED, tools=True)
    run_(first, 2, ends=GONE, partial='Lager meldet: Written')
    again()
    claim = hand_over(native, owner, device, first)
    assert claim.status_code == 200, claim.text
    context = claim.json()['context']
    assert 'lager@example.test' in context and 'versand@example.test' in context, context
    assert 'einkauf@example.test' not in context and 'Written' not in context, context
    # The device of another person reaches nothing of it.
    assert claimed(native, theirs, first).status_code == 404


@pytest.mark.parametrize('may', [True, False], ids=['may read notes', 'may only take tasks'])
def test_a_device_gets_only_the_calls_a_run_on_it_may_read(may, monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    device = owner.post('/api/devices', json={'name': 'Synthetic desktop'}).json()
    asked = submit(owner, 'Hallo', tools=True)
    hears(monkeypatch, asked)
    first = follows(owner, asked, 'Und was war noch?')
    hears(monkeypatch, first, ends=GONE)
    # A way on beside it that broke off: the notice names its call, and the turn handed over does not read it.
    beside = submit(owner, 'Leg den Zettel an', tools=True)
    hears(monkeypatch, beside, writes_note, ends=GONE)
    with connection() as db:
        db.execute('UPDATE tasks t SET rerun_of=a.id,conversation_id=a.conversation_id FROM tasks a WHERE a.id=%s '
                   'AND t.id=%s', (asked, beside))

    if not may:
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY['tasks','desktop'] WHERE id=%s", (device['id'],))
    claim = hand_over(rust_server, owner, device, first)
    assert claim.status_code == 200, claim.text
    context = claim.json()['context']
    assert 'lumen_notes_create, receipt' in context and ('Gelegt' in context) is may, context


@pytest.mark.parametrize('ending', ['failed', 'cancelled'])
def test_a_retry_that_holds_the_same_step_shows_one_card(monkeypatch, isolated_database, rust_server, ending):
    anna, ben = person('Anna'), person('Ben')
    chat = group(anna, ben)
    send_to(ben, chat, 'Bitte leg alles ab.').raise_for_status()
    first = submit(anna.client, 'Leg den Zettel an', tools=True)

    def holds(native):
        value(call(native, 'lumen_chat_read', {'chat': chat}, 2))
        assert value(call(native, 'lumen_notes_create', {'title': 'Zettel', 'body': 'Gelegt'}, 3))['done'] is False

    hears(monkeypatch, first, holds, ends=GONE)
    if ending == 'cancelled':
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled',revision=revision+1 WHERE id=%s", (first,))
    again = redo(rust_server, anna.client, first)
    hears(monkeypatch, again, holds)
    with connection() as db:
        open_cards = [str(row['task_id']) for row in db.execute(
            "SELECT a.task_id FROM acts a JOIN tasks t ON t.id=a.task_id WHERE a.state='proposed' AND t.state<>'cancelled'")]
    # One card, on the retry: it is the run that asks now and says that this waits. The failed run's card goes over to
    # it; a stopped run's card can never be allowed, so the retry brings its own.
    assert open_cards == [again]
