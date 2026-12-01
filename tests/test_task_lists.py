"""The standard lists of tasks and conversations leave out a run nobody watched when nothing came of it.

One read condition (`task_read::listed!`) for every list, whatever kind of run it is: nobody watched it, it
is finished, it did not reach the person (no notice of its own) and nothing waits on her. `dismissed` is not
used for it: that is the person's own removal of a conversation. A list that can show everything still does.
"""
from uuid import uuid4

from database import connection
from rust_tool_fixture import invoke, running
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

SEEN = ("old", "chat", "told", "asked", "silent", "failed")


def stored(user, name, ago, watched=False, state="completed"):
    identity = uuid4()
    with connection() as db:
        db.execute("""INSERT INTO tasks(id,conversation_id,data_owner,actor_id,prompt,title,idempotency_key,request_hash,
                      state,watched,result,created) VALUES(%s,%s,%s,%s,%s,%s,%s,'test',%s,%s,'Antwort',now()-%s::interval)""",
                   (identity, identity, user["data_owner"], user["id"], name, name, str(identity), state, watched, ago))
    return str(identity)


def test_a_run_nobody_watched_and_nothing_came_of_is_left_out_of_the_standard_lists(rust_server):
    client, user = account()
    this = running(client, user)
    ids = {
        # Written before anybody's watching was recorded: its watching is unknown, so it stays listed.
        "old": stored(user, "old", "3 days"),
        "chat": stored(user, "chat", "2 days", watched=True),
        "told": stored(user, "told", "5 hours"),
        "asked": stored(user, "asked", "4 hours"),
        "silent": stored(user, "silent", "3 hours"),
        # Not finished well: the person should see that it failed.
        "failed": stored(user, "failed", "2 hours", state="failed"),
    }
    with connection() as db:
        # It reached her (a notice of its own) ...
        db.execute("INSERT INTO notifications(user_id,data_owner,title,task_id) VALUES(%s,%s,'Gemeldet',%s)", (user["id"], user["data_owner"], ids["told"]))
        # ... or something waits on her.
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,asked,state) VALUES(gen_random_uuid(),%s,%s,'note','notes','Notiz','{}'::jsonb,true,'proposed')""",
                   (user["id"], ids["asked"]))

    def listed(path):
        response = rust_server.get(path, headers=auth(client))
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()}

    shown = {name for name in SEEN if ids[name] in listed("/api/tasks?limit=100")}
    assert shown == set(SEEN) - {"silent"}
    # What can show everything, shows everything.
    assert {name for name in SEEN if ids[name] in listed("/api/tasks?limit=100&include_dismissed=true")} == set(SEEN)
    # The list of conversations (five to a page): the same condition, and no extra parameter.
    pages, path = set(), "/api/conversations"
    while path:
        page = rust_server.get(path, headers=auth(client)).json()
        pages |= {row["id"] for row in page["items"]}
        path = page["next"] and "/api/conversations?before=" + page["next"]
    assert {name for name in SEEN if ids[name] in pages} == set(SEEN) - {"silent"}
    # The model's own list of recent tasks.
    assert {name for name in SEEN if ids[name] in {row["id"] for row in invoke(this, "lumen_tasks_list", {})}} == set(SEEN) - {"silent"}
    # The run is not removed: it is whole, readable by its id and `dismissed` is not set.
    one = rust_server.get("/api/tasks/" + ids["silent"], headers=auth(client))
    assert one.status_code == 200 and one.json()["dismissed"] is False
