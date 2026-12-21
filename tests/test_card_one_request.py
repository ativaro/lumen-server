"""Her yes, her no or her „Zurücknehmen“ to a card of several steps is one request for all of them (`acts::decide_card`,
`acts::undo_card`).

The page used to send one request per step, one after the other. A page that was closed, reloaded or put to sleep after the first
answer left the other steps on the card, and the conversation was never woken: it hears of the card when the last step is answered
(`wake::allowed`). Now the steps she saw go in one request, in the order of the card, answered one after the other as hers (like
the request of a single step). Where one step is refused the card stops there: the ones before stay answered, the rest stays."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from database import connection
from test_chat_lumen import people  # noqa: F401
from test_chat_window_acts import step as window_step, window_of
from test_desktop_confirmation import OVER, lapse
from test_desktop_seat import DECISION, seat
from test_held_changes import decide, ended, haus, notes, steps
from test_lumen_acts import held
from test_rust_api import auth, rust_server  # noqa: F401
from test_woken_after_allowed import GONE, holds, leaves_when, others_words_read, slow_inserts, turns, until

TITLES = ["Eins", "Zwei", "Drei"]


def card(anna, ben, titles=TITLES):
    """A run that has read what others wrote and holds one note for each title; the run is over when she decides."""
    run = others_words_read(anna, ben)
    for title in titles:
        holds(run, "lumen_notes_create", dict(title=title, body="x"))
    made = steps(anna, run)
    assert len(made) == len(titles)
    ended(run)
    return run, made


def told_in_order(run):
    """The titles in the order the woken turn is told of the steps (`wake::allowed`: the order they were decided in)."""
    prompt = turns(run)[1]["prompt"]
    return sorted(TITLES, key=prompt.index)


def test_one_yes_for_the_whole_card_answers_every_step_in_the_order_given_and_wakes_once(isolated_database, rust_server, people):
    anna, ben, _ = people
    run, made = card(anna, ben)
    answer = anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in made], allow=True))
    assert answer.status_code == 200, answer.text
    assert [row["state"] for row in answer.json()] == ["done"] * 3 and [row["id"] for row in answer.json()] == [row["id"] for row in made]
    assert notes(anna) == sorted(TITLES) and len(turns(run)) == 2, "the card is answered: the conversation is woken once"
    assert told_in_order(run) == TITLES
    # The order is the card's: the last of the ids is the step that answers the card.
    other, made = card(anna, ben)
    anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in reversed(made)], allow=True))
    assert told_in_order(other) == TITLES[::-1]


def test_one_no_for_the_whole_card_declines_every_step_and_wakes_once(isolated_database, rust_server, people):
    anna, ben, _ = people
    run, made = card(anna, ben)
    answer = anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in made], allow=False))
    assert answer.status_code == 200, answer.text
    assert [row["state"] for row in answer.json()] == ["declined"] * 3 and notes(anna) == []
    assert len(turns(run)) == 2 and "declined" in turns(run)[1]["prompt"]


def test_a_step_that_is_refused_stops_the_card_where_it_is(isolated_database, rust_server, people):
    anna, ben, _ = people
    run, made = card(anna, ben)
    assert decide(anna, made[1])["state"] == "done"
    # The first is answered, the second is decided already (409), the third stays on the card: nobody woke the conversation.
    refused = anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in made], allow=True))
    assert refused.status_code == 409 and "schon entschieden" in refused.json()["detail"], refused.text
    assert [row["state"] for row in steps(anna, run)] == ["done", "done", "proposed"] and len(turns(run)) == 1
    assert decide(anna, made[2])["state"] == "done" and len(turns(run)) == 2


def test_a_step_that_fails_does_not_stop_the_card_and_the_conversation_is_told_of_both(isolated_database, rust_server, people):
    """A tool that fails is no refusal of her answer (`failed`, 200): the card goes on, as when the page sent one request each."""
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    holds(run, "lumen_drive_edit", GONE)
    holds(run, "lumen_drive_create_folder", dict(name="Ablage"))
    edit, folder = steps(anna, run)
    ended(run)
    answer = anna.client.post("/api/acts/decision", json=dict(ids=[edit["id"], folder["id"]], allow=True))
    assert answer.status_code == 200 and [row["state"] for row in answer.json()] == ["failed", "done"], answer.text
    prompt = turns(run)[1]["prompt"]
    assert len(turns(run)) == 2 and "not done: Datei nicht gefunden." in prompt and "Ablage" in prompt, prompt


def test_a_card_is_a_list_of_ids_and_a_yes_or_no(isolated_database, rust_server, people):
    anna, ben, _ = people
    run, made = card(anna, ben)
    ids = [row["id"] for row in made]
    for body in (dict(ids=ids), dict(allow=True), dict(ids="x", allow=True), dict(ids=["x"], allow=True), dict(ids=[], allow=True), dict(ids=ids, allow=True, more=1)):
        assert anna.client.post("/api/acts/decision", json=body).status_code == 422, body
    # Nothing was decided by any of them.
    assert [row["state"] for row in steps(anna, run)] == ["proposed"] * 3 and len(turns(run)) == 1


def test_a_step_named_twice_is_refused_before_any_step_is_answered(isolated_database, rust_server, people):
    """The answer to a list that names a step twice is no half answer: nothing is answered, nothing is taken back."""
    anna, ben, _ = people
    run, made = card(anna, ben)
    ids = [made[0]["id"], made[1]["id"], made[0]["id"]]
    assert anna.client.post("/api/acts/decision", json=dict(ids=ids, allow=True)).status_code == 422
    assert [row["state"] for row in steps(anna, run)] == ["proposed"] * 3 and len(turns(run)) == 1
    assert anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in made], allow=True)).status_code == 200
    assert anna.client.post("/api/acts/undo", json=dict(ids=ids)).status_code == 422
    assert anna.client.post("/api/acts/undo", json=dict(ids=[])).status_code == 422
    assert [row["state"] for row in steps(anna, run)] == ["done"] * 3


def test_the_page_leaves_right_after_the_tap_and_every_step_of_the_card_is_still_answered(isolated_database, rust_server, people):
    """Her answer is hers, not the connection's (N20-1): the page is gone while the first step is being made, and the others are
    answered all the same, the conversation is woken once."""
    anna, ben, _ = people
    run, made = card(anna, ben)
    slow_inserts("documents", 1)

    def making():
        return any(row["state"] == "executing" for row in steps(anna, run))

    body = json.dumps(dict(ids=[row["id"] for row in made], allow=True)).encode()
    leaves_when(rust_server, anna.client, "/api/acts/decision", making, body)
    assert until(lambda: len(turns(run)) == 2, 40), "the conversation was not woken"
    assert [row["state"] for row in steps(anna, run)] == ["done"] * 3 and notes(anna) == sorted(TITLES)


def at_once(server, who, requests):
    """Requests that two windows (or a page that sends them together) make at the very same moment."""
    gate = threading.Barrier(len(requests))

    def send(request):
        path, body = request
        gate.wait()
        return server.post(path, headers=auth(who.client), json=body)

    with ThreadPoolExecutor(len(requests)) as pool:
        return list(pool.map(send, requests))


def test_the_steps_of_a_card_answered_at_the_same_moment_wake_the_conversation_once(isolated_database, rust_server, people):
    """Two windows answer different steps of one card at once: whichever is last wakes the conversation, and it wakes once."""
    anna, ben, _ = people
    for _ in range(3):
        run, made = card(anna, ben)
        answers = at_once(rust_server, anna, [(f"/api/acts/{row['id']}/decision", dict(allow=True)) for row in made])
        assert [answer.status_code for answer in answers] == [200] * 3, [answer.text for answer in answers]
        assert until(lambda: len(turns(run)) == 2) and [row["state"] for row in steps(anna, run)] == ["done"] * 3
        assert len(turns(run)) == 2, "woken more than once"


def project_card(people):
    """Three changes of one project on one card: each is made on the state the one before left (`acts::chain`)."""
    home = haus(people)
    at = home.stored()["revision"]
    made = home.held(("lumen_project_update", dict(revision=at, title="Hof", notes="", archived=False)),
                     ("lumen_project_task_create", dict(title="Zähler ablesen")),
                     ("lumen_project_update", dict(revision=at, title="Haus", notes="Keller", archived=False)))
    assert [decide(home.anna, row)["state"] for row in made] == ["done"] * 3
    return home, made


def test_taking_a_card_back_goes_through_the_steps_in_the_order_given_and_stops_at_the_first_refusal(isolated_database, rust_server, people):
    home, made = project_card(people)
    ids = [row["id"] for row in made]
    # The earliest first would override the later ones: it is refused, and nothing was taken back.
    first = home.anna.client.post("/api/acts/undo", json=dict(ids=ids))
    assert first.status_code == 409, first.text
    assert [row["state"] for row in steps(home.anna, {"id": made[0]["task_id"]})] == ["done"] * 3
    # Newest first, as the card says: all three, in one request.
    back = home.anna.client.post("/api/acts/undo", json=dict(ids=ids[::-1]))
    assert back.status_code == 200, back.text
    assert [row["state"] for row in back.json()] == ["undone"] * 3
    assert (home.stored()["title"], home.stored()["notes"]) == ("Haus", "")
    # A step that is refused (here one taken back by hand before) stops the rest: the ones before it stay taken back, the ones after it stay.
    home, made = project_card(people)
    ids = [row["id"] for row in made]
    assert home.anna.client.post(f"/api/acts/{ids[1]}/undo").status_code == 200
    stopped = home.anna.client.post("/api/acts/undo", json=dict(ids=[ids[2], ids[1], ids[0]]))
    assert stopped.status_code == 409 and "nicht mehr zurücknehmen" in stopped.json()["detail"], stopped.text
    assert [row["state"] for row in steps(home.anna, {"id": made[0]["task_id"]})] == ["done", "undone", "undone"]


def test_the_page_leaves_right_after_the_tap_and_every_step_of_the_card_is_still_taken_back(isolated_database, rust_server, people):
    anna, ben, _ = people
    run, made = card(anna, ben, TITLES[:2])
    assert [decide(anna, row)["state"] for row in made] == ["done"] * 2
    # The database takes its time over her notice of each way back: she leaves while the first is being taken back.
    slow_inserts("notifications", 1)

    def asleep():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event='PgSleep' AND datname=current_database()").fetchone()["n"] > 0

    body = json.dumps(dict(ids=[row["id"] for row in made][::-1])).encode()
    leaves_when(rust_server, anna.client, "/api/acts/undo", asleep, body)
    assert until(lambda: [row["state"] for row in steps(anna, run)] == ["undone"] * 2, 40), [row["state"] for row in steps(anna, run)]
    assert notes(anna) == []


def test_her_yes_and_her_way_back_of_a_whole_card_over_the_window_count_only_with_her_key_and_her_confirmation(isolated_database):
    """The chat window of a desktop answers a card as it answers a step: no yes before her key, no way back after her confirmation is over."""
    owner, user, device, _, window = window_of()
    ids = [str(held(owner, user, "lumen_notes_create", dict(title=title, body="x"))) for title in ("Eins", "Zwei")]
    refused = window.post("/api/acts/decision", json=dict(ids=ids, allow=True))
    assert refused.status_code == 403 and DECISION in refused.json()["detail"], refused.text
    assert [window_step(window, row)["state"] for row in ids] == ["proposed"] * 2
    seat(device["id"])
    taken = window.post("/api/acts/decision", json=dict(ids=ids, allow=True))
    assert taken.status_code == 200 and [row["state"] for row in taken.json()] == ["done"] * 2, taken.text
    lapse(device["id"])
    over = window.post("/api/acts/undo", json=dict(ids=ids[::-1]))
    assert over.status_code == 403 and OVER in over.json()["detail"], over.text
    assert [window_step(window, row)["state"] for row in ids] == ["done"] * 2
    with connection() as db:
        db.execute("UPDATE devices SET confirmed_until=now()+interval '1 day' WHERE id=%s", (device["id"],))
    back = window.post("/api/acts/undo", json=dict(ids=ids[::-1]))
    assert back.status_code == 200 and [row["state"] for row in back.json()] == ["undone"] * 2, back.text


def posting(server, who):
    return lambda path, body: server.post(path, headers=auth(who.client), json=body)


def state(who, run, row):
    return next(step["state"] for step in steps(who, run) if step["id"] == row["id"])


def long_step(who, other, name):
    """A step of somebody else that takes four seconds in the database: it holds one of the two work places all that time."""
    run = others_words_read(who, other)
    holds(run, "lumen_drive_create_folder", dict(name=name))
    (row,) = steps(who, run)
    ended(run)
    return run, row


def test_the_card_gives_its_work_place_back_between_its_steps(isolated_database, rust_server, people):
    """Every step takes a work place of the server for itself (two for all writes, `notes::work_slot`) and gives it back, as a request
    of its own did: a card of slow steps does not keep one of the two for as long as it lasts. The other place is taken by a long
    step of somebody else; a write of a third person that has to wait for a place gets the one the card gives back between two of
    its steps, and is not turned away after its two seconds."""
    anna, ben, cleo = people
    run, made = card(anna, ben, TITLES + ["Vier"])
    lang, long = long_step(ben, anna, "Lang")
    short = others_words_read(cleo, anna)
    due = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    holds(short, "lumen_notification_remind", dict(title="Dazwischen", due=due))
    (between,) = steps(cleo, short)
    ended(short)
    # Each note of the card takes a second; the long step takes four.
    slow_inserts("documents", 1)
    slow_inserts("file_folders", 4)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(posting(rust_server, ben), f"/api/acts/{long['id']}/decision", dict(allow=True))
        assert until(lambda: state(ben, lang, long) == "executing")
        whole = pool.submit(posting(rust_server, anna), "/api/acts/decision", dict(ids=[row["id"] for row in made], allow=True))
        assert until(lambda: any(row["state"] == "executing" for row in steps(anna, run)))
        answer = posting(rust_server, cleo)(f"/api/acts/{between['id']}/decision", dict(allow=True))
        assert answer.status_code == 200 and answer.json()["state"] == "done", answer.text
        assert whole.result().status_code == 200 and first.result().status_code == 200
    assert [row["state"] for row in steps(anna, run)] == ["done"] * 4 and len(turns(run)) == 2
    assert state(ben, lang, long) == "done"


def test_a_step_that_gets_no_work_place_stops_the_card_where_it_is(isolated_database, rust_server, people):
    """The place the card gives back after its first step is taken by somebody who was waiting for it, and the other one is held by
    a long step: the next step of the card is turned away after two seconds like a request of its own (503), and the card stops
    there like at a refusal: the step before stays answered, the rest stays on the card, nothing is woken. The rest is answered
    the next time."""
    anna, ben, cleo = people
    run, made = card(anna, ben)
    lang, first = long_step(ben, anna, "Lang eins")
    _, second = long_step(cleo, anna, "Lang zwei")
    slow_inserts("documents", 1.5)
    slow_inserts("file_folders", 4)
    with ThreadPoolExecutor(3) as pool:
        one = pool.submit(posting(rust_server, ben), f"/api/acts/{first['id']}/decision", dict(allow=True))
        assert until(lambda: state(ben, lang, first) == "executing")
        whole = pool.submit(posting(rust_server, anna), "/api/acts/decision", dict(ids=[row["id"] for row in made], allow=True))
        assert until(lambda: any(row["state"] == "executing" for row in steps(anna, run)))
        # It waits for the place of the card, which the card gives back after its first step; the next step of the card finds none.
        two = pool.submit(posting(rust_server, cleo), f"/api/acts/{second['id']}/decision", dict(allow=True))
        turned_away = whole.result()
        assert one.result().status_code == 200 and two.result().status_code == 200
    assert turned_away.status_code == 503 and "beschäftigt" in turned_away.json()["detail"], turned_away.text
    assert [row["state"] for row in steps(anna, run)] == ["done", "proposed", "proposed"] and len(turns(run)) == 1
    rest = posting(rust_server, anna)("/api/acts/decision", dict(ids=[row["id"] for row in made[1:]], allow=True))
    assert rest.status_code == 200 and [row["state"] for row in rest.json()] == ["done"] * 2
    assert len(turns(run)) == 2
