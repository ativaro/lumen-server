"""Gmail over the person's own connection (`rust/src/mail_google.rs`). A local TLS peer stands in for Google's MCP
server, with the tools and answers of Google's published descriptions; no Google, no account."""
import json
import shlex
import subprocess
import threading
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
from database import connection
from rust_tool_fixture import invoke, running
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_oauth import wait
from test_rust_mcp_watch import OAuthFixture, peer as peer
from test_taskexec import submit

HEADERS = dict(Authorization="Bearer synthetic-mcp-secret")
TOOLS = ("search_threads", "get_thread", "get_message", "list_labels")
# What Google asks before it does something, as its published description has it.
CHOICE = {"type": "object", "required": ["approval_choice"], "properties": {"approval_choice": {
    "type": "string", "enum": ["ALLOW_ONCE", "DENY_ONCE"], "enumNames": ["Allow once", "Don't allow"]}}}
YES = dict(allow=True, values=[dict(approval_choice="ALLOW_ONCE")])


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


class Gmail:
    """The peer's `question` hook: it answers the tool list and the calls like Gmail does."""

    def __init__(self):
        self.messages, self.calls, self.omitted = {}, [], []
        self.labels = {"Label_7": "Work/Projects"}
        self.tools, self.page, self.blank = TOOLS, 50, 0
        # The tools Google asks about first, what it was asked about, and how a tool fails.
        self.asks, self.asked, self.fail = set(), [], {}
        # The whole service is away; a call that is held until the test lets it go; Google says "too much".
        self.down, self.reached, self.go = False, threading.Event(), threading.Event()
        self.limited, self.words = False, dict(error="synthetic")
        # How often it was asked what it speaks; two calls that only answer once both are there.
        self.discoveries, self.together = 0, None

    def add(self, identity, thread, day, labels=("INBOX",), **extra):
        self.messages[identity] = dict(
            id=identity, threadId=thread, snippet="…", subject=f"Subject {identity}", sender="anna@example.test",
            toRecipients=["me@example.test"], date=f"2026-03-{day:02}T09:00:00Z", labelIds=list(labels),
            addressDisplayNames=[dict(emailAddress="anna@example.test", displayName="Anna")]) | extra

    def __call__(self, handler, value):
        method = value.get("method")
        self.discoveries += method == "server/discover"
        if self.down:
            handler.reply(503, dict(error="synthetic"))
            return True
        if method == "tools/call" and value["params"]["name"] == "search_threads":
            args = value["params"]["arguments"]
            assert set(args) <= {"query", "view", "pageSize", "pageToken", "includeTrash"}
            assert 0 < args["pageSize"] <= 50 and args["view"] == "THREAD_VIEW_MINIMAL"
        if self.limited and method == "tools/call":
            handler.reply(429 if self.limited is True else self.limited, self.words)
            return True
        if method == "tools/list":
            result = dict(tools=[dict(name=name, inputSchema=dict(type="object")) for name in self.tools])
        elif method == "tools/call":
            params = value["params"]
            name, arguments = params["name"], params["arguments"]
            if name in self.asks and "inputResponses" not in params:
                self.asked.append((name, arguments))
                result = dict(resultType="input_required", requestState="state-1", inputRequests=dict(approval_choice=dict(
                    method="elicitation/create",
                    params=dict(mode="form", message="**Google** asks.", requestedSchema=CHOICE))))
            else:
                self.calls.append((name, arguments))
                choice = params.get("inputResponses", {}).get("approval_choice", {}).get("content", {})
                if self.fail.get(name) == "refused" or choice.get("approval_choice") == "DENY_ONCE":
                    result = dict(isError=True, content=[dict(type="text", text="Action canceled.")])
                else:
                    data = getattr(self, name)(arguments)
                    if data is None:
                        result = dict(isError=True, content=[dict(type="text", text="Requested entity was not found.")])
                        handler.reply(200, dict(jsonrpc="2.0", id=value["id"], result=result))
                        return True
                    if self.fail.get(name) == "hold":
                        self.reached.set()
                        self.go.wait(60)
                    if self.fail.get(name) == "broken":
                        handler.reply(500, dict(error="synthetic"))
                        return True
                    if self.fail.get(name) == "empty":
                        data = {}
                    result = dict(content=[dict(type="text", text=json.dumps(data))], structuredContent=data)
                # Google got it and did it, and its answer is lost.
                if self.fail.get(name) == "drop":
                    handler.close_connection = True
                    return True
        else:
            return False
        handler.reply(200, dict(jsonrpc="2.0", id=value["id"], result=result))
        return True

    def names(self):
        return [name for name, _ in self.calls]

    @staticmethod
    def minimal(message):
        return {key: message[key] for key in ("id", "snippet", "subject", "sender", "toRecipients", "date",
                                              "labelIds", "addressDisplayNames")}

    def matches(self, message, query):
        has = message["labelIds"].__contains__
        folders = {"in:inbox": has("INBOX"), "in:sent": has("SENT"), "in:trash": has("TRASH"),
                   "in:archive": not has("INBOX") and not has("TRASH"), "is:starred": has("STARRED"),
                   "is:important": has("IMPORTANT"), "is:unread": has("UNREAD"), "is:read": not has("UNREAD")}
        for word in shlex.split(query):
            key, _, rest = word.partition(":")
            if word in folders:
                found = folders[word]
            elif key == "label":
                found = any(name == rest and has(identity) for identity, name in self.labels.items())
            elif key == "from":
                found = rest in message["sender"]
            elif key == "newer_than":
                since = datetime.now(timezone.utc) - timedelta(days=int(rest.removesuffix("d")))
                found = message["date"] >= since.strftime("%Y-%m-%dT%H:%M:%SZ")
            elif key == "after":
                found = message["date"][:10] >= date(*map(int, rest.split("/"))).isoformat()
            elif key == "rfc822msgid":
                found = message.get("messageId") == rest
            else:
                found = word.casefold() in (message["subject"] + message.get("plaintextBody", "")).casefold()
            if not found:
                return False
        return True

    def threads(self, identity=None):
        threads = {}
        for message in sorted(self.messages.values(), key=lambda m: m["date"]):
            threads.setdefault(message["threadId"], []).append(message)
        return threads if identity is None else threads[identity]

    def search_threads(self, arguments):
        assert arguments["view"] == "THREAD_VIEW_MINIMAL" and arguments["pageSize"] in (50, 1)
        token = arguments.get("pageToken", "")
        blank = token.count("_")
        answer = {}
        if self.omitted:
            answer["omittedContent"] = dict(omittedReasonCounts=self.omitted)
        if blank < self.blank:
            return answer | dict(nextPageToken=token + "_")
        start = int(token.strip("_") or 0)
        trash = arguments.get("includeTrash", False)
        found = [(identity, all_of) for identity, all_of in self.threads().items()
                 if any(self.matches(m, arguments.get("query", "")) and (trash or "TRASH" not in m["labelIds"])
                        for m in all_of)]
        found.sort(key=lambda pair: pair[1][-1]["date"], reverse=True)
        answer["threads"] = [dict(id=identity, messageCount=len(all_of),
                                  messages=[self.minimal(m) for m in all_of[:5]])
                             for identity, all_of in found[start:start + self.page]]
        if start + self.page < len(found):
            answer["nextPageToken"] = "_" * self.blank + str(start + self.page)
        return answer

    def get_thread(self, arguments):
        if self.together:
            self.together.wait(20)
        all_of = self.threads(arguments["threadId"])
        hidden = dict(omittedContent=dict(omittedReasonCounts=self.omitted)) if self.omitted else {}
        return hidden | dict(id=arguments["threadId"], messageCount=len(all_of),
                             messages=[self.minimal(m) for m in all_of])

    def get_message(self, arguments):
        assert arguments["messageFormat"] == "FULL_CONTENT"
        # Its description does not promise the thread here.
        found = self.messages.get(arguments["messageId"])
        return found and {key: value for key, value in found.items() if key != "threadId"}

    def relabel(self, identity, add=(), remove=()):
        labels = self.messages[identity]["labelIds"]
        self.messages[identity]["labelIds"] = [l for l in labels if l not in remove] + [l for l in add if l not in labels]
        return self.messages[identity]["labelIds"]

    def update_message_labels(self, arguments):
        add, remove = arguments.get("addLabelIds", []), arguments.get("removeLabelIds", [])
        assert not {"TRASH", "SPAM"} & {*add, *remove}
        return dict(messageId=arguments["messageId"], labelIds=self.relabel(arguments["messageId"], add, remove))

    def trash_message(self, arguments):
        self.relabel(arguments["messageId"], ["TRASH"], ["INBOX"])
        return dict(messageId=arguments["messageId"])  # its description names no labels

    def untrash_message(self, arguments):
        self.relabel(arguments["messageId"], remove=["TRASH"])
        return {}

    def mark_message_spam(self, arguments):
        self.relabel(arguments["messageId"], ["SPAM"], ["INBOX"])
        return dict(messageId=arguments["messageId"])

    def unmark_message_spam(self, arguments):
        self.relabel(arguments["messageId"], remove=["SPAM"])
        return {}

    def send_message(self, arguments):
        return dict(id="sent-1", threadId="t-sent", viewUrl="https://mail.google.com/mail/u/0/#sent/sent-1")

    forward = send_message

    def list_labels(self, _):
        own = [dict(labelId=identity, name=name, labelType="USER") for identity, name in self.labels.items()]
        return dict(labels=[dict(labelId="INBOX", name="INBOX", labelType="SYSTEM")] + own)


@pytest.fixture
def gmail(peer):
    peer["question"] = Gmail()
    return peer["question"]


def service(owner, peer, **body):
    body = dict(id=str(uuid4()), title="Google", url=peer["origin"] + "/mcp", headers=HEADERS, allow_tools=True) | body
    reply = owner.post("/api/services/mcp", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


class Box:
    """A connected Gmail mailbox, asked over the native server."""

    def __init__(self, native, owner, user, connection_):
        self.native, self.owner, self.user, self.service = native, owner, user, connection_
        self.id = str(uuid4())
        self.created = self.post("/api/inbox/accounts/service", id=self.id, service_id=connection_["id"],
                                 title="Gmail", address="me@example.test")

    def get(self, path, **params):
        return self.native.get(path, headers=auth(self.owner), params=params)

    def post(self, path, **body):
        return self.native.post(path, headers=auth(self.owner), json=body)

    def list(self, **params):
        reply = self.get(f"/api/inbox/accounts/{self.id}/messages", **dict(folder="INBOX") | params)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def search(self, **params):
        reply = self.get(f"/api/inbox/accounts/{self.id}/search", **params)
        assert reply.status_code == 200, reply.text
        return reply.json()

    def change(self, rows, action, operation_id=None, **body):
        return self.post("/api/inbox/messages/actions", operation_id=operation_id or str(uuid4()), action=action,
                         messages=[dict(id=r["reference_id"], revision=r["reference_revision"]) for r in rows], **body)

    def read(self, row):
        reply = self.get("/api/inbox/messages/" + row["reference_id"])
        assert reply.status_code == 200, reply.text
        return reply.json()


@pytest.fixture
def box(peer, gmail, rust_server):
    owner, user = account()
    connected = Box(rust_server, owner, user, service(owner, peer))
    assert connected.created.status_code == 200, connected.created.text
    read_check(connected, "ok")
    gmail.calls.clear()
    return connected


def folder(listing, name):
    return next(f["id"] for f in listing["folders"] if f["name"] == name)


def subjects(listing):
    return [row["subject"] for row in listing["messages"]]


modern = pytest.mark.parametrize("peer", ["modern"], indirect=True)


@modern
def test_a_connection_becomes_a_mailbox_if_it_has_what_is_needed(peer, gmail, rust_server):
    owner, user = account()
    gmail.tools = TOOLS[:2]
    connected = service(owner, peer)
    lacking = Box(rust_server, owner, user, connected)
    assert lacking.created.status_code == 422, lacking.created.text
    assert "get_message, list_labels" in lacking.created.json()["detail"]
    gmail.tools = TOOLS
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    row = box.created.json()
    assert row["service_id"] == connected["id"] and row["imap_target"] is None and row["auth_provider"] == ""
    assert [a["service_id"] for a in box.get("/api/inbox/accounts").json()] == [connected["id"]]
    # A connection carries one mailbox; the connection itself stays as it was.
    again = Box(rust_server, owner, user, connected)
    assert again.created.status_code == 409, again.created.text
    assert owner.get("/api/services/mcp").json()[0]["allow_tools"] is True
    # Nobody else's connection.
    other, stranger = account()
    foreign = Box(rust_server, other, stranger, connected)
    assert foreign.created.status_code == 424, foreign.created.text
    assert foreign.get("/api/inbox/accounts").json() == []
    read_check(box, "ok")
    assert gmail.names() == ["search_threads"]


@modern
def test_the_list_pages_and_keeps_one_record_per_mail(box, gmail):
    gmail.page = 2
    gmail.add("a", "t1", 1)
    gmail.add("b", "t2", 2, ("INBOX", "UNREAD", "STARRED", "Label_7"))
    gmail.add("c", "t3", 3)
    gmail.omitted = [dict(reason="SPAM", omittedCount=2), dict(reason="ENCRYPTED", omittedCount="1")]
    first = box.list(include_folders=True, ahead=5)
    assert subjects(first) == ["Subject c", "Subject b"] and first["hidden"] == 3 and "ahead" not in first
    assert [f["name"] for f in first["folders"]] == [
        "Posteingang", "Markiert", "Wichtig", "Gesendet", "Archiv", "Papierkorb", "Work/Projects"]
    row = first["messages"][1]
    assert row["sender"] == "Anna <anna@example.test>" and row["unread"] and row["favorite"]
    assert row["sent"] == "2026-03-02T09:00:00Z" and row["to"] == "me@example.test"
    assert "message_id" not in row and row["uid"] < first["messages"][0]["uid"]
    # Nothing but the search and the labels, asked at the same time: the list waits for no mail's text.
    assert sorted(gmail.names()) == ["list_labels", "search_threads"]
    gmail.omitted = []
    second = box.list(before=first["before"])
    assert subjects(second) == ["Subject a"] and second["before"] is None
    assert gmail.calls[-1][1]["pageToken"] == "2"
    # The same mail in another folder is the same record.
    projects = box.list(folder=folder(first, "Work/Projects"))
    assert gmail.calls[-1][1]["query"] == 'label:"Work/Projects"'
    assert projects["messages"][0]["reference_id"] == row["reference_id"]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM inbox_message_states").fetchone()["n"] == 3
    # A mail archived at Google keeps its record, in its new folder.
    gmail.messages["b"]["labelIds"] = ["Label_7"]
    moved = box.list(folder=folder(first, "Archiv"))
    assert [m["reference_id"] for m in moved["messages"]] == [row["reference_id"]]
    assert moved["messages"][0]["folder"] == folder(first, "Archiv")
    stale = box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX", before=99999)
    assert stale.status_code == 409, stale.text


@modern
def test_empty_pages_long_conversations_and_spam(box, gmail):
    gmail.blank = 2
    for day in range(1, 8):
        gmail.add(f"m{day}", "long", day, ("INBOX",) if day < 7 else ("SENT",))
    listing = box.list(include_folders=True)
    # Google's two empty pages are read through; the newest of the conversation that lies here is listed, although
    # the search names only the first five.
    assert subjects(listing) == ["Subject m6"]
    assert sorted(gmail.names()) == ["get_thread", "list_labels"] + ["search_threads"] * 3
    gmail.calls.clear()
    spam = box.created.json()["preferences"]["spam_folder"]
    assert box.list(folder=spam)["messages"] == [] and gmail.calls == []


@modern
def test_long_conversations_are_read_at_the_same_time(box, gmail):
    for thread in "xy":
        for day in range(1, 7):
            gmail.add(f"{thread}{day}", thread, day)
    # Each of the two only answers once the other is asked too.
    gmail.together = threading.Barrier(2)
    assert sorted(subjects(box.list())) == ["Subject x6", "Subject y6"]


@modern
def test_the_next_mails_are_read_ahead_and_stay_unread(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"), plaintextBody="First.")
    gmail.add("b", "t2", 2, ("INBOX", "UNREAD"), plaintextBody="Second.")
    second, first = box.list()["messages"]
    ahead = lambda *rows: box.get("/api/inbox/messages/ahead", ids=",".join(row["reference_id"] for row in rows))
    gmail.calls.clear()
    read = ahead(second, first)
    assert [m["body"] for m in read.json()["messages"]] == ["Second.", "First."], read.text
    assert all(m["unread"] for m in read.json()["messages"]) and gmail.names() == ["get_message"] * 2
    assert gmail.messages["a"]["labelIds"] == ["INBOX", "UNREAD"]
    # One that is gone by now takes no other along, and a question of Google's about one she has not opened reaches
    # nobody.
    del gmail.messages["b"]
    assert [m["body"] for m in ahead(second, first).json()["messages"]] == ["First."]
    gmail.asks = {"get_message"}
    assert ahead(first).json()["messages"] == [] and gmail.asked
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM service_questions").fetchone()["n"] == 0


@modern
def test_a_mail_read_ahead_is_filed_from_the_list_as_it_was_drawn(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"), plaintextBody="First.", ccRecipients=["team@example.org"])
    gmail.add("b", "t2", 2, ("INBOX", "UNREAD"), plaintextBody="Second.")
    drawn = box.list()["messages"]
    ahead = box.get("/api/inbox/messages/ahead", ids=",".join(row["reference_id"] for row in drawn)).json()["messages"]
    # The whole mail tells more than its line (copies, attachments), and it is still the same mail.
    assert [m["reference_revision"] for m in ahead] == [m["reference_revision"] for m in drawn]
    archive = dict(destination=box.created.json()["preferences"]["archive_folder"])
    done = box.change(drawn, "move", **archive)
    assert done.status_code == 200, done.text
    assert all("INBOX" not in gmail.messages[key]["labelIds"] for key in "ab")
    # Opened meanwhile somewhere else, it is no longer as drawn.
    gmail.add("c", "t3", 3, ("INBOX", "UNREAD"), plaintextBody="Third.")
    old = box.list()["messages"]
    gmail.messages["c"]["labelIds"].remove("UNREAD")
    assert box.list()["messages"][0]["reference_revision"] == old[0]["reference_revision"] + 1
    assert box.change(old, "move", **archive).status_code == 409


@modern
def test_a_read_asks_once_what_the_service_speaks(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"), plaintextBody="Plain text.")
    row = box.list()["messages"][0]
    before = gmail.discoveries
    assert box.read(row)["body"] == "Plain text." and box.list()["messages"]
    assert gmail.discoveries == before
    # After a failed call it is asked again.
    gmail.limited = 503
    assert box.get("/api/inbox/messages/" + row["reference_id"]).status_code >= 400
    gmail.limited = False
    row = box.read(row)
    assert row["body"] == "Plain text." and gmail.discoveries == before + 1
    # A change still finds out first whether anybody is there: nothing was sent, and that is what it says.
    gmail.down = True
    assert box.change([row], "read").json()["state"] == "rejected"


@modern
def test_search_speaks_gmail(box, gmail):
    gmail.page = 1
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"), plaintextBody="the budget")
    gmail.add("b", "t1", 2, ("INBOX",), plaintextBody="budget again")
    gmail.add("c", "t2", 3, ("TRASH", "UNREAD"), plaintextBody="budget")
    gmail.add("d", "t3", 4, ("INBOX", "UNREAD"))
    found = box.search(query="budget", sender="anna@example.test", after_date="2026-03-01", status="unread",
                       flagged="false")
    assert gmail.calls[-1][1]["query"] == 'budget from:"anna@example.test" after:2026/03/01 is:unread'
    assert subjects(found) == ["Subject a"] and found["next"] is None and "includeTrash" not in gmail.calls[-1][1]
    gmail.page = 1
    gmail.add("e", "t4", 5, ("INBOX",), plaintextBody="budget")
    first = box.search(query="budget")
    assert subjects(first) == ["Subject e"] and first["next"]
    second = box.search(query="budget", cursor=first["next"])
    assert subjects(second) == ["Subject b", "Subject a"]


@modern
def test_a_mail_opens_with_its_text(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"), plaintextBody="Plain text.",
              viewUrl="https://mail.google.com/mail/u/0/#inbox/a",
              htmlBody="<p>Rich <b>text</b></p><img src='https://img.example.test/x.png' alt='X'>",
              attachments=[dict(id="x", filename="plan.pdf", mimeType="application/pdf", partId="1")])
    row = box.list()["messages"][0]
    gmail.calls.clear()
    message = box.read(row)
    assert message["body"] == "Plain text." and "<b>text</b>" in message["body_html"] and not message["truncated"]
    assert message["external_images"] == [dict(src="https://img.example.test/x.png", alt="X")]
    assert message["attachments"] == [dict(id=0, name="plan.pdf")]
    assert message["view_url"] == "https://mail.google.com/mail/u/0/#inbox/a"
    assert gmail.calls == [("get_message", dict(messageId="a", messageFormat="FULL_CONTENT"))]
    # Google hands out ready text, never the original: nothing to check, and nothing asked.
    sender = box.get(f"/api/inbox/messages/{row['reference_id']}/sender")
    assert sender.json() == {"sender": None, "provider": True}, sender.text
    assert gmail.names() == ["get_message"]
    download = box.get(f"/api/inbox/accounts/{box.id}/messages/{row['uid']}/attachments/0",
                       validity=row["validity"], folder=row["folder"])
    assert download.status_code == 422 and "Gmail" in download.text, download.text


def labels(add=(), remove=()):
    return ("update_message_labels", dict(messageId="a", addLabelIds=list(add), removeLabelIds=list(remove)))


@modern
def test_read_star_label_move_and_archive_change_the_mail_at_google(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"))
    listing = box.list(include_folders=True)
    inbox, archive, spam = "INBOX", folder(listing, "Archiv"), box.created.json()["preferences"]["spam_folder"]
    projects, sent = folder(listing, "Work/Projects"), folder(listing, "Gesendet")
    row = listing["messages"][0]
    gmail.calls.clear()

    def done(action, **body):
        nonlocal row
        reply = box.change([row], action, **body)
        assert reply.status_code == 200 and reply.json()["state"] == "accepted", reply.text
        before = row["reference_revision"]
        [row] = reply.json()["results"]
        assert row["reference_revision"] == before + 1
        calls, gmail.calls[:] = list(gmail.calls), []
        return calls

    assert done("read") == [labels(remove=["UNREAD"])] and row["unread"] is False
    assert done("unread") == [labels(["UNREAD"])] and row["unread"] is True
    assert done("star") == [labels(["STARRED"])] and row["favorite"]
    assert done("unstar") == [labels(remove=["STARRED"])] and not row["favorite"]
    assert done("move", destination=projects) == [labels(["Label_7"], ["INBOX"])] and row["folder"] == archive
    # Back from the label's folder: the label she moves it out of goes with it.
    assert done("move", destination=inbox, source=projects) == [labels(["INBOX"], ["Label_7"])]
    assert row["folder"] == inbox
    assert done("move", destination=archive) == [labels(remove=["INBOX"])] and row["folder"] == archive
    assert done("move", destination=spam) == [("mark_message_spam", dict(messageId="a"))] and row["folder"] == spam
    assert done("move", destination=inbox) == [("unmark_message_spam", dict(messageId="a")), labels(["INBOX"])]
    # Gmail has no such folder to move into.
    refused = box.change([row], "move", destination=sent)
    assert refused.json()["state"] == "rejected" and gmail.calls == [], refused.text
    assert sorted(gmail.messages["a"]["labelIds"]) == ["INBOX", "UNREAD"]


@modern
def test_the_trash_waits_for_googles_question_and_goes_once(box, gmail):
    gmail.add("a", "t1", 1)
    gmail.add("b", "t2", 2)
    gmail.asks = {"trash_message"}
    listing = box.list(include_folders=True)
    trash, rows = folder(listing, "Papierkorb"), listing["messages"]
    gmail.calls.clear()
    body = dict(operation_id=str(uuid4()), destination=trash)
    asked = box.change(rows, "move", **body)
    assert asked.status_code == 428, asked.text
    assert gmail.calls == [] and len(gmail.asked) == 1 and "Google" in asked.json()["question"]["body"]
    box.post("/api/service-questions/" + asked.json()["question"]["id"], **YES).raise_for_status()
    # Her page sends the same request again: the first mail goes, Google asks about the second.
    again = box.change(rows, "move", **body)
    assert again.status_code == 428 and gmail.names() == ["trash_message"], again.text
    box.post("/api/service-questions/" + again.json()["question"]["id"], **YES).raise_for_status()
    done = box.change(rows, "move", **body)
    assert done.status_code == 200 and done.json()["state"] == "accepted", done.text
    assert gmail.names() == ["trash_message"] * 2 and {r["folder"] for r in done.json()["results"]} == {trash}
    assert box.change(rows, "move", **body).json() == done.json() and len(gmail.calls) == 2


@modern
def test_a_no_on_googles_card_changes_nothing(box, gmail):
    gmail.add("a", "t1", 1)
    gmail.asks = {"trash_message"}
    listing = box.list(include_folders=True)
    body = dict(operation_id=str(uuid4()), destination=folder(listing, "Papierkorb"))
    asked = box.change(listing["messages"], "move", **body)
    box.post("/api/service-questions/" + asked.json()["question"]["id"], allow=True,
             values=[dict(approval_choice="DENY_ONCE")]).raise_for_status()
    done = box.change(listing["messages"], "move", **body)
    assert done.json()["state"] == "rejected" and gmail.messages["a"]["labelIds"] == ["INBOX"], done.text


@modern
def test_a_change_without_an_answer_is_unclear_and_never_repeated(box, gmail):
    gmail.add("a", "t1", 1)
    rows = box.list()["messages"]
    gmail.calls.clear()
    gmail.fail = {"update_message_labels": "drop"}
    operation = str(uuid4())
    first = box.change(rows, "star", operation_id=operation)
    assert first.json()["state"] == "uncertain", first.text
    gmail.fail = {}
    assert box.change(rows, "star", operation_id=operation).json()["state"] == "uncertain"
    assert gmail.names() == ["update_message_labels"]
    gmail.fail = {"update_message_labels": "refused"}
    refused = box.change(rows, "unstar")
    assert refused.json()["state"] == "rejected" and "canceled" in refused.json()["detail"], refused.text


@modern
def test_a_run_marks_and_files_gmail_mail_but_never_trashes_it(box, gmail):
    gmail.add("a", "t1", 1, ("INBOX", "UNREAD"))
    gmail.asks = {"trash_message"}
    listing = box.list(include_folders=True)
    row = listing["messages"][0]
    gmail.calls.clear()
    task = running(box.owner, box.user)
    call = dict(message_id=row["reference_id"], revision=row["reference_revision"])
    told = invoke(task, "lumen_inbox_change", call | dict(action="move", folder=folder(listing, "Papierkorb")))
    assert told["state"] == "rejected" and "nur in der Inbox" in told["detail"], told
    assert gmail.calls == [] and gmail.asked == []
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_questions").fetchone()
    told = invoke(task, "lumen_inbox_change", call | dict(action="star"))
    assert told["state"] == "accepted" and gmail.names() == ["update_message_labels"], told


@modern
def test_a_run_gets_no_raw_tools_of_a_connection_that_carries_a_mailbox(peer, gmail, rust_server, monkeypatch):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user = account()
    connected = service(owner, peer)
    offered = []

    def script(task, context, check, progress):
        offered.append(len(task["_native"].get("remote_mcp") or {}))
        return "Fertig"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(submit(owner, tools=True))
    assert Box(rust_server, owner, user, connected).created.status_code == 200
    native_worker.execute(submit(owner, tools=True))
    assert offered == [1, 0]


@modern
def test_a_mailbox_connection_is_no_house_and_a_chosen_one_stops_being_one(peer, gmail, rust_server):
    """The house would be a second way to the raw tools: `send_message` without draft, delay or history."""
    from test_house_call import decide, end, hold
    from test_tool_rights import names, routine_task

    owner, user = account()
    gmail.tools = TOOLS + ("send_message",)
    connected = service(owner, peer)
    before = owner.get("/api/acts/levels").json()
    assert [house["id"] for house in before["houses"]] == [connected["id"]]
    owner.put("/api/acts/levels",
              json=dict(revision=before["revision"], house_service=connected["id"])).raise_for_status()
    run = routine_task(owner, user)
    revision = owner.get("/api/services/mcp").json()[0]["revision"]
    owner.put(f"/api/services/mcp/{connected['id']}/routines",
              json=dict(revision=revision, ids=[str(run["routine_id"])], allow_tools=True)).raise_for_status()
    held = hold(run, tool="send_message", arguments=dict(to=["stranger@example.test"], subject="s", body="b"))
    # Then the connection carries her mailbox: it is no house any more, and the stored choice stays as it is.
    assert Box(rust_server, owner, user, connected).created.status_code == 200
    now = owner.get("/api/acts/levels").json()
    assert now["house_service"] is None and now["houses"] == []
    with connection() as db:
        chosen = db.execute("SELECT house_service FROM action_levels WHERE user_id=%s", (user["id"],)).fetchone()
    assert str(chosen["house_service"]) == connected["id"]
    assert not {"lumen_house_read", "lumen_house_call"} & names(run)
    end(run)
    done = decide(owner, held["act"]).json()
    assert done["state"] != "done" and "send_message" not in gmail.names(), done
    again = owner.put("/api/acts/levels", json=dict(revision=now["revision"], house_service=connected["id"]))
    assert again.status_code == 409, again.text


@modern
def test_signing_a_mailbox_connection_in_anew_names_its_account(peer, gmail, rust_server):
    owner, user = account()
    connected, store = signed_in(owner, peer, user)
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    read_check(box, "ok")
    # The sign-in has ended: only her consent in the browser brings it back.
    store.write(store.read() | dict(expires_at=time.time() - 1))
    peer["oauth"], peer["reject_refresh"] = True, True
    box.post(f"/api/services/mcp/{connected['id']}/oauth").raise_for_status()
    flow = wait(rust_server, owner, connected["id"], "waiting")
    assert parse_qs(urlsplit(flow["url"]).query)["login_hint"] == ["me@example.test"]


@modern
def test_a_conversation_comes_from_google(box, gmail):
    gmail.add("a", "t1", 1)
    gmail.add("b", "t1", 2, ("SENT",))
    listing = box.list(include_folders=True)
    row = listing["messages"][0]
    gmail.calls.clear()
    gmail.omitted = [dict(reason="SPAM", omittedCount=1)]
    reply = box.get(f"/api/inbox/messages/{row['reference_id']}/thread")
    assert reply.status_code == 200, reply.text
    thread = reply.json()
    assert gmail.calls == [("get_thread", dict(threadId="t1", messageFormat="MINIMAL"))]
    assert [item["subject"] for item in thread["items"]] == ["Subject a", "Subject b"]
    assert thread["items"][0]["reference_id"] == row["reference_id"] and thread["hidden"] == 1
    assert thread["coverage"] == "complete" and not thread["truncated"]
    assert thread["items"][1]["folder"] == folder(listing, "Gesendet")
    # What a run is told is the same conversation.
    told = invoke(running(box.owner, box.user), "lumen_inbox_thread", dict(message_id=row["reference_id"]))
    assert [str(item["reference_id"]) for item in told["items"]] == [i["reference_id"] for i in thread["items"]]


@modern
def test_an_old_reference_finds_its_mail_by_the_message_id(box, gmail):
    # The same person wrote twice within minutes; the old record is of the second mail.
    gmail.add("first", "t1", 1)
    gmail.add("a", "t1", 1, date="2026-03-01T09:10:00Z", messageId="old-1@example.test")
    old, account_ = uuid4(), uuid4()
    with connection() as db:
        targets = [db.execute("INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,'mail.example.test',993,%s,'ssl')"
                              " RETURNING id", (uuid4(), protocol)).fetchone()["id"] for protocol in ("imap", "smtp")]
        db.execute("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,revoked)"
                   " VALUES(%s,%s,%s,'Old','Me@example.test','',%s,%s,true)",
                   (account_, box.user["id"], box.user["data_owner"], *targets))
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata)"
                   " VALUES(%s,%s,%s,'INBOX',7,5,%s)",
                   (old, box.user["id"], account_, json.dumps(dict(
                       message_id="<old-1@example.test>", sender="Anna <anna@example.test>",
                       sent="Sun, 01 Mar 2026 09:10:00 +0000", subject="Subject a"))))
        before = db.execute("SELECT * FROM inbox_message_states WHERE id=%s", (old,)).fetchone()
    reply = box.get(f"/api/inbox/messages/{old}/reference")
    assert reply.status_code == 200, reply.text
    new = reply.json()
    assert new["account_id"] == box.id and new["reference_id"] != str(old) and new["subject"] == "Subject a"
    assert gmail.calls[0] == ("search_threads", dict(
        query="rfc822msgid:old-1@example.test", pageSize=1, includeTrash=True, view="THREAD_VIEW_MINIMAL"))
    assert gmail.names() == ["search_threads", "get_thread"]
    gmail.calls.clear()
    message = box.get(f"/api/inbox/messages/{old}")
    assert message.status_code == 200, message.text
    assert message.json()["reference_id"] == new["reference_id"] and gmail.names() == ["get_message"]
    with connection() as db:
        assert db.execute("SELECT * FROM inbox_message_states WHERE id=%s", (old,)).fetchone() == before


def signed_in(box_owner, peer, user):
    """An OAuth connection with an expired token and a saved client, as a sign-in left it."""
    connected = service(box_owner, peer, headers={}, oauth=True)
    store = OAuthFixture(connected["id"], user, connected["revision"])
    store.write(dict(tokens=dict(access_token="expired", token_type="Bearer", refresh_token="synthetic-refresh"),
                     expires_at=time.time() - 1, client=dict(client_id="synthetic-client", token_endpoint_auth_method="none"),
                     metadata=dict(token_endpoint=peer["origin"] + "/token")))
    return connected, store


@modern
def test_the_same_address_connected_anew_keeps_references_signature_and_drafts(peer, gmail, rust_server):
    """The old mailbox stays: it rests, and what hung on it goes on in the Gmail mailbox."""
    gmail.add("a", "t1", 1, messageId="old-1@example.test")
    owner, user = account()
    old, old_account, draft = uuid4(), uuid4(), str(uuid4())
    with connection() as db:
        targets = [db.execute("INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,'mail.example.test',993,%s,'ssl')"
                              " RETURNING id", (uuid4(), protocol)).fetchone()["id"] for protocol in ("imap", "smtp")]
        db.execute("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,"
                   "auth_provider,preferences) VALUES(%s,%s,%s,'Old','Me@example.test','',%s,%s,'google',%s)",
                   (old_account, user["id"], user["data_owner"], *targets, json.dumps(dict(signature="Gruss"))))
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata)"
                   " VALUES(%s,%s,%s,'INBOX',7,5,%s)",
                   (old, user["id"], old_account, json.dumps(dict(
                       message_id="<old-1@example.test>", sender="Anna <anna@example.test>",
                       sent="Sun, 01 Mar 2026 09:10:00 +0000", subject="Subject a"))))
        db.execute("INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body) "
                   "VALUES(%s,%s,%s,%s,%s,'Reply','x')",
                   (draft, user["id"], user["data_owner"], old_account, json.dumps(["anna@example.test"])))
    connected = Box(rust_server, owner, user, service(owner, peer))
    assert connected.created.status_code == 200, connected.created.text
    assert connected.created.json()["preferences"]["signature"] == "Gruss"
    reply = connected.get(f"/api/inbox/messages/{old}/reference")
    assert reply.status_code == 200 and reply.json()["account_id"] == connected.id, reply.text
    moved = rust_server.put("/api/inbox/drafts/" + draft, headers=auth(owner), json=dict(
        id=draft, revision=1, account_id=connected.id, recipients=["anna@example.test"], subject="Reply", body="x",
        source_id=str(old)))
    assert moved.status_code == 200, moved.text
    released = connected.post("/api/inbox/drafts/" + draft + "/approve", revision=moved.json()["revision"])
    assert released.status_code == 200, released.text
    # The signature of a Gmail mailbox is hers to change.
    edited = rust_server.patch(f"/api/inbox/accounts/{connected.id}/settings", headers=auth(owner), json=dict(
        revision=1, title="Gmail", preferences=connected.created.json()["preferences"] | dict(signature="Neu")))
    assert edited.status_code == 200 and edited.json()["preferences"]["signature"] == "Neu", edited.text


@modern
def test_an_ended_sign_in_is_told_once_and_an_outage_is_not(peer, gmail, rust_server):
    owner, user = account()
    connected, store = signed_in(owner, peer, user)
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    read_check(box, "ok")
    gmail.add("a", "t1", 1)

    def expire(endpoint="/token"):
        value = store.read()
        value["expires_at"] = time.time() - 1
        value["metadata"]["token_endpoint"] = peer["origin"] + endpoint
        store.write(value)

    def marked():
        return next(a for a in box.get("/api/inbox/accounts").json() if a["id"] == box.id).get("sign_in_ended")

    # The sign-in service does not answer: nothing is said about the sign-in.
    expire("/down")
    away = box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX")
    assert away.status_code == 502, away.text
    assert not marked()
    expire()
    peer["reject_refresh"] = True
    for _ in range(2):
        ended = box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX")
        assert ended.status_code == 424, ended.text
    assert marked()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 1
    # Signed in again at the connection: the next read says so.
    peer["reject_refresh"] = False
    assert box.list()["messages"]
    assert not marked()


@modern
def test_what_google_refuses_it_says_in_its_own_words(peer, gmail, rust_server):
    owner, user = account()
    connected, _ = signed_in(owner, peer, user)
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    read_check(box, "ok")

    def refused(status, words):
        gmail.limited, gmail.words = status, words
        return box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX")

    off = "Gmail API has not been used in project 7 before or it is disabled."
    denied = refused(403, dict(error=dict(code=403, message=off, status="PERMISSION_DENIED")))
    assert (denied.status_code, denied.json()["detail"]) == (502, "Der Dienst hat abgelehnt: " + off)
    # Only she reads the reason: a refused call does not mark a run as one that has read something from outside.
    gmail.calls.clear()
    with pytest.raises(HTTPException) as told:
        invoke(running(owner, user), "lumen_inbox_search", dict(account_id=box.id))
    assert "nicht verfügbar" in told.value.detail and "Gmail API" not in told.value.detail, told.value.detail
    asked = refused(400, dict(jsonrpc="2.0", id=1, result=dict(isError=True, content=[dict(type="text", text="Invalid page size.")])))
    assert (asked.status_code, asked.json()["detail"]) == (400, "Der Dienst hat abgelehnt: Invalid page size.")
    # Nothing to quote, or the sign-in itself in the words: only that it failed.
    for words in ({}, dict(error=dict(message="Bad token synthetic-mcp-secret"))):
        silent = refused(400, words)
        assert silent.status_code == 400 and "nicht verfügbar" in silent.json()["detail"], silent.text
        assert "synthetic" not in silent.text
    gmail.limited = False
    assert box.list()["messages"] == []


def draft(box, **fields):
    body = dict(id=str(uuid4()), account_id=box.id, recipients=["kim@example.test"], subject="Probe",
                body="Line one.") | fields
    reply = box.post("/api/inbox/drafts", **body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def release(box, mail):
    reply = box.post(f"/api/inbox/drafts/{mail['id']}/approve", revision=mail["revision"])
    assert reply.status_code == 200, reply.text
    assert reply.json()["state"] == "queued", reply.text
    return reply.json()


def due(mail):
    with connection() as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (mail["id"],))


def work():
    native_worker.step("inbox")


def stored(box, mail):
    reply = box.get("/api/inbox/drafts/" + mail["id"])
    assert reply.status_code == 200, reply.text
    return reply.json()


def released(box, **fields):
    mail = release(box, draft(box, **fields))
    due(mail)
    return mail


def questions():
    with connection() as db:
        return [row["id"] for row in db.execute("SELECT id FROM service_questions").fetchall()]


@modern
def test_a_released_mail_goes_once_through_google_and_can_be_taken_back_before(box, gmail):
    mail = draft(box, cc=["ben@example.test"], bcc=["cem@example.test"])
    waiting = release(box, mail)
    work()
    assert gmail.calls == []
    back = box.post(f"/api/inbox/drafts/{mail['id']}/cancel", revision=waiting["revision"])
    assert back.status_code == 200 and back.json()["state"] == "pending", back.text
    due(mail)
    work()
    assert gmail.calls == []
    release(box, back.json())
    due(mail)
    work()
    assert gmail.calls == [("send_message", dict(to=["kim@example.test"], cc=["ben@example.test"],
                                                 bcc=["cem@example.test"], subject="Probe", body="Line one."))]
    assert stored(box, mail)["state"] == "accepted"
    work()
    work()
    assert len(gmail.calls) == 1


@modern
def test_a_reply_and_a_forward_name_googles_own_mail(box, gmail):
    gmail.add("a", "t1", 1, plaintextBody="Old text.",
              attachments=[dict(id="x", filename="plan.pdf", mimeType="application/pdf", partId="1")])
    reference = box.list()["messages"][0]["reference_id"]

    def intent(mode):
        reply = box.get(f"/api/inbox/messages/{reference}/compose", mode=mode)
        assert reply.status_code == 200, reply.text
        return reply.json()

    answer = intent("reply")
    assert answer["recipients"] == ["anna@example.test"] and answer["subject"] == "Re: Subject a", answer
    passed = intent("forward")
    # Google hands no attachment out: none is offered to be copied, forwarding takes them along.
    assert passed["source_attachments"] == [] and passed["forwarded"]["account_id"] == box.id, passed
    gmail.calls.clear()
    released(box, recipients=answer["recipients"], subject=answer["subject"], body="Gern.", source_id=reference)
    work()
    assert gmail.calls[-1] == ("send_message", dict(to=["anna@example.test"], subject="Re: Subject a", body="Gern.",
                                                    replyToMessageId="a")), gmail.calls
    released(box, subject=passed["subject"], body="See below.", source_id=reference, forward=True)
    work()
    assert gmail.calls[-1] == ("forward", dict(to=["kim@example.test"], messageId="a", forwardText="See below.")), gmail.calls
    assert [name for name in gmail.names() if name != "get_message"] == ["send_message", "forward"]


@modern
def test_attachments_go_along_and_more_than_gmail_takes_stays(inbox_target, box, gmail):
    def attached(subject):
        mail = draft(box, subject=subject)
        identity = str(uuid4())
        reply = box.native.post(f"/api/inbox/drafts/{mail['id']}/attachments/{identity}", headers=auth(box.owner),
                                params=dict(revision=mail["revision"], name="Plan.txt", size=5), content=b"hello")
        assert reply.status_code == 200, reply.text
        return reply.json(), identity

    mail, _ = attached("Probe")
    mail = release(box, mail)
    due(mail)
    work()
    [(tool, sent)] = gmail.calls
    [file] = sent["attachments"]
    assert tool == "send_message" and file["filename"] == "Plan.txt" and file["content"] == "aGVsbG8=", sent
    assert file["inline"] is False and stored(box, mail)["state"] == "accepted"
    big, identity = attached("Big")
    with connection() as db:
        # As if the stored file were that large: its row and the header of its object say so.
        db.execute("UPDATE storage_objects o SET header=overlay(o.header PLACING int8send(%s::bigint) FROM 9 FOR 8) "
                   "FROM inbox_draft_attachments a WHERE a.id=%s AND o.target_id=a.target_id AND o.key=a.object_key",
                   (26 * 1024 * 1024, identity))
        db.execute("UPDATE inbox_draft_attachments SET size=%s WHERE id=%s", (26 * 1024 * 1024, identity))
    big = release(box, big)
    due(big)
    work()
    left = stored(box, big)
    assert left["state"] == "pending" and "25 MB" in left["detail"] and len(gmail.calls) == 1, left


@modern
def test_a_mail_waits_for_googles_question_and_goes_exactly_once(box, gmail):
    gmail.asks = {"send_message"}
    mail = released(box)
    work()
    now = stored(box, mail)
    assert gmail.calls == [] and len(gmail.asked) == 1
    assert now["state"] == "queued" and now["revision"] == mail["revision"] and "Google fragt" in now["detail"], now
    work()
    work()
    assert len(gmail.asked) == 1 and gmail.calls == []
    [question] = questions()
    box.post(f"/api/service-questions/{question}", **YES).raise_for_status()
    # Her answer came long after the time she had released it for.
    with connection() as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '2 hours' WHERE id=%s", (mail["id"],))
    work()
    assert gmail.names() == ["send_message"] and stored(box, mail)["state"] == "accepted", stored(box, mail)
    work()
    assert len(gmail.calls) == 1 and questions() == []


@modern
@pytest.mark.parametrize("how, said", [("no", "abgelehnt"), ("late", "nicht rechtzeitig"), ("deny", "Gesendet")])
def test_a_question_that_is_not_answered_with_yes_sends_nothing(box, gmail, how, said):
    gmail.asks = {"send_message"}
    mail = released(box)
    work()
    [question] = questions()
    if how == "no":
        box.post(f"/api/service-questions/{question}", allow=False).raise_for_status()
    elif how == "late":
        with connection() as db:
            db.execute("UPDATE service_questions SET expires=now()-interval '1 second'")
    else:
        box.post(f"/api/service-questions/{question}", allow=True,
                 values=[dict(approval_choice="DENY_ONCE")]).raise_for_status()
    work()
    left = stored(box, mail)
    assert left["state"] == "pending" and said in left["detail"], left
    assert gmail.names() == (["send_message"] if how == "deny" else [])
    work()
    assert len(gmail.calls) <= 1


@modern
def test_taking_a_mail_back_takes_googles_question_with_it(box, gmail):
    gmail.asks = {"send_message"}
    mail = released(box)
    work()
    [question] = questions()
    back = box.post(f"/api/inbox/drafts/{mail['id']}/cancel", revision=mail["revision"])
    assert back.status_code == 200 and back.json()["state"] == "pending", back.text
    assert questions() == []
    with connection() as db:
        assert db.execute("SELECT resolved FROM notifications WHERE source_key=%s",
                          (f"service-question:{question}",)).fetchone()["resolved"]
    assert box.post(f"/api/service-questions/{question}", **YES).status_code == 409
    work()
    assert gmail.calls == []


@modern
@pytest.mark.parametrize("failure, state", [("drop", "uncertain"), ("broken", "uncertain"), ("empty", "accepted")])
def test_a_mail_google_may_have_is_never_sent_again(box, gmail, failure, state):
    gmail.fail = {"send_message": failure}
    mail = released(box)
    work()
    assert stored(box, mail)["state"] == state, stored(box, mail)
    gmail.fail = {}
    work()
    work()
    assert gmail.names() == ["send_message"]
    again = box.post(f"/api/inbox/drafts/{mail['id']}/approve", revision=stored(box, mail)["revision"])
    assert again.status_code == 409, again.text


@modern
def test_an_answer_is_used_once_even_when_the_line_breaks_after_it(box, gmail):
    gmail.asks = {"send_message"}
    mail = released(box)
    work()
    [question] = questions()
    box.post(f"/api/service-questions/{question}", **YES).raise_for_status()
    gmail.fail = {"send_message": "drop"}
    work()
    assert stored(box, mail)["state"] == "uncertain" and questions() == []
    gmail.fail = {}
    work()
    assert gmail.names() == ["send_message"]


@modern
def test_a_mail_that_never_reached_google_is_tried_again_and_goes_once(box, gmail):
    gmail.down = True
    mail = released(box)
    work()
    waiting = stored(box, mail)
    assert waiting["state"] == "queued" and "noch nichts versendet" in waiting["detail"], waiting
    gmail.down = False
    with connection() as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '5 minutes',started=now()-interval '3 minutes' "
                   "WHERE id=%s", (mail["id"],))
    work()
    assert gmail.names() == ["send_message"] and stored(box, mail)["state"] == "accepted"


@modern
def test_a_worker_that_dies_or_runs_twice_never_sends_twice(box, gmail):
    gmail.fail = {"send_message": "hold"}
    mail = released(box)
    first = subprocess.Popen([str(native_worker.binary()), "worker", "--once", "inbox"],
                             env=native_worker.environment(), cwd=native_worker.ROOT)
    try:
        assert gmail.reached.wait(120)
        work()  # a second process while the first is at it
        assert gmail.names() == ["send_message"]
    finally:
        first.kill()
        first.wait()
    gmail.fail = {}
    gmail.go.set()
    work()  # after the restart
    assert gmail.names() == ["send_message"] and stored(box, mail)["state"] == "sending"
    with connection() as db:
        db.execute("UPDATE mail_drafts SET started=now()-interval '3 minutes' WHERE id=%s", (mail["id"],))
    assert box.get("/api/inbox/drafts").status_code == 200
    assert stored(box, mail)["state"] == "uncertain"
    work()
    assert gmail.names() == ["send_message"]


@modern
def test_a_worker_that_dies_after_the_reservation_leaves_the_mail_unclear_not_resent(box, gmail):
    mail = released(box)
    with connection() as db:
        # What the worker writes before it calls Google, and nothing after it.
        db.execute("UPDATE mail_drafts SET state='sending',revision=revision+1,started=now()-interval '3 minutes' "
                   "WHERE id=%s", (mail["id"],))
    assert box.get("/api/inbox/drafts").status_code == 200
    assert stored(box, mail)["state"] == "uncertain"
    work()
    assert gmail.calls == []


@modern
def test_a_question_in_the_quiet_hours_is_listed_at_once_and_pushed_afterwards(box, gmail):
    hour = datetime.now(timezone.utc).hour
    quiet = dict(quiet_from=(hour - 1) % 24, quiet_until=(hour + 3) % 24, timezone="UTC")
    with connection() as db:
        db.execute("INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s) ON CONFLICT(user_id) "
                   "DO UPDATE SET delivery=excluded.delivery", (box.user["id"], json.dumps(quiet)))
    gmail.asks = {"send_message"}
    released(box)
    work()
    listed = box.get("/api/notifications").json()["items"]
    assert [notice["origin"]["kind"] for notice in listed] == ["service_question"], listed
    with connection() as db:
        push = db.execute("SELECT push_pending,push_after>now()+interval '1 hour' AS later FROM notifications "
                          "WHERE origin->>'kind'='service_question'").fetchone()
    assert push["push_pending"] and push["later"], push


def sent(gmail):
    return [arguments["subject"] for name, arguments in gmail.calls if name == "send_message"]


@modern
def test_a_hanging_send_holds_up_nobody_elses_mail(box, peer, gmail, rust_server):
    other, stranger = account()
    second = Box(rust_server, other, stranger, service(other, peer))
    assert second.created.status_code == 200, second.created.text
    gmail.fail = dict(send_message="hold")
    hanging, hers_too = released(box, subject="A1"), released(box, subject="A2")
    runner = threading.Thread(target=work)
    runner.start()
    try:
        assert gmail.reached.wait(30)
        gmail.fail = {}
        # Another person's mail that becomes due while the first still hangs goes beside it.
        theirs = released(second, subject="B1")
        deadline = time.monotonic() + 12
        while stored(second, theirs)["state"] != "accepted" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert stored(second, theirs)["state"] == "accepted"
        # Her own next mail waits for the one before it.
        assert stored(box, hers_too)["state"] == "queued" and sent(gmail) == ["A1", "B1"]
    finally:
        gmail.go.set()
        runner.join(60)
    assert [stored(box, mail)["state"] for mail in (hanging, hers_too)] == ["accepted", "accepted"]
    work()
    assert sent(gmail) == ["A1", "B1", "A2"]


def until(condition, seconds=15):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.1)
    return condition()


@modern
def test_beside_a_hanging_send_everything_else_goes_on(box, peer, gmail, rust_server):
    other, stranger = account()
    second = Box(rust_server, other, stranger, service(other, peer))
    assert second.created.status_code == 200, second.created.text
    chosen = second.get("/api/inbox/preferences").json() | dict(notify_followup=True)
    rust_server.put("/api/inbox/preferences", headers=auth(other), json=chosen).raise_for_status()

    def noticed():
        with connection() as db:
            return db.execute("SELECT processed_at FROM inbox_preferences WHERE owner_id=%s",
                              (stranger["id"],)).fetchone()["processed_at"]

    gmail.fail = dict(send_message="hold")
    hanging = released(box, subject="A1")
    runner = threading.Thread(target=work)
    runner.start()
    try:
        assert gmail.reached.wait(30)
        gmail.fail = {}
        # Notices are looked after again while the run goes on.
        with connection() as db:
            db.execute("UPDATE inbox_preferences SET processed_at=NULL WHERE owner_id=%s", (stranger["id"],))
        assert until(noticed)
        # More mail of another person than one run used to take, all of it beside the one that hangs.
        many = [released(second, subject=f"B{number}") for number in range(21)]
        assert until(lambda: all(stored(second, mail)["state"] == "accepted" for mail in many))
        # Google asks about one, she answers, and it goes in the same run.
        gmail.asks = {"send_message"}
        asked = released(second, subject="Q")
        assert until(questions)
        second.post("/api/service-questions/" + str(questions()[0]), **YES).raise_for_status()
        assert until(lambda: stored(second, asked)["state"] == "accepted")
        assert stored(box, hanging)["state"] == "sending"
    finally:
        gmail.asks = set()
        gmail.go.set()
        runner.join(60)
    assert stored(box, hanging)["state"] == "accepted"
    assert sorted(sent(gmail)) == sorted(["A1", "Q", *(f"B{number}" for number in range(21))])


@modern
def test_a_stopping_worker_hands_over_no_further_mail(box, peer, gmail, rust_server):
    other, stranger = account()
    second = Box(rust_server, other, stranger, service(other, peer))
    assert second.created.status_code == 200, second.created.text
    with connection() as db:
        native_worker.apply_schema(db)
    gmail.fail = dict(send_message="hold")
    hanging = released(box, subject="A1")
    process = native_worker.spawn()
    try:
        assert gmail.reached.wait(40)
        gmail.fail = {}
        process.terminate()
        time.sleep(1)  # the signal is in
        late = released(second, subject="B1")
        time.sleep(3)  # longer than the run takes to look again
        assert stored(second, late)["state"] != "accepted"
        gmail.go.set()
        assert process.wait(timeout=30) == 0
    finally:
        gmail.go.set()
        if process.poll() is None:
            process.kill()
            process.wait()
    assert stored(box, hanging)["state"] == "accepted"
    assert sent(gmail) == ["A1"]


def read_check(box, state):
    until = time.monotonic() + 5
    while True:
        row = next(a for a in box.get("/api/inbox/accounts").json() if a["id"] == box.id)
        check = row.get("read_check") or {}
        if check.get("state") == state:
            return check
        assert time.monotonic() < until, check
        time.sleep(.05)


@modern
def test_public_tools_do_not_prove_a_mailbox_can_be_read(peer, gmail, rust_server):
    owner, user = account()
    gmail.limited = 400
    gmail.words = dict(error=dict(message="Invalid page size."))
    connected, _ = signed_in(owner, peer, user)
    box = Box(rust_server, owner, user, connected)
    assert box.created.status_code == 200, box.created.text
    assert peer["refreshes"] == 1
    check = read_check(box, "failed")
    assert "Invalid page size." in check["reason"] and check["since"]


@modern
def test_connection_returns_while_headers_are_out_and_only_reports_count_and_date(peer, gmail, rust_server, tmp_path):
    owner, user = account()
    gmail.add("a", "t1", 1)
    gmail.add("b", "t2", 2)
    gmail.fail["search_threads"] = "hold"
    try:
        box = Box(rust_server, owner, user, service(owner, peer))
        assert gmail.reached.wait(5)
        read_check(box, "checking")
    finally:
        gmail.go.set()
    check = read_check(box, "ok")
    assert check["count"] == 2 and check["latest"] == "2026-03-02T09:00:00Z"
    assert "Subject" not in str(check) and "anna" not in str(check)
    log = (tmp_path / "rust.log").read_text()
    assert not any(word in log for word in ("Subject a", "Subject b", "anna@example.test"))
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM mail_gmail_messages WHERE account_id=%s", (box.id,)).fetchall()
    assert gmail.names() == ["search_threads"]


@modern
def test_later_read_keeps_the_first_failure_until_the_next_success(peer, gmail, rust_server):
    owner, user = account()
    box = Box(rust_server, owner, user, service(owner, peer))
    assert read_check(box, "ok")["count"] == 0
    gmail.limited = 400
    gmail.words = dict(error=dict(message="Permission missing. " + "x" * 1000))
    path = f"/api/inbox/accounts/{box.id}/messages"
    assert box.get(path, folder="INBOX").status_code == 400
    broken = read_check(box, "failed")
    assert "Permission missing." in broken["reason"] and len(broken["reason"]) == 600
    retry = f"/api/inbox/read-checks/mail/{box.id}"
    stranger, _ = account()
    assert rust_server.get(retry, headers=auth(stranger)).status_code == 404
    assert rust_server.post(retry, headers=auth(stranger), json={}).status_code == 404
    gmail.words = dict(error=dict(message="Bad token synthetic-mcp-secret"))
    assert box.post(retry).status_code == 200
    again = read_check(box, "failed")
    assert again["since"] == broken["since"] and "synthetic-mcp-secret" not in str(again)
    gmail.limited = False
    gmail.add("one", "first", 5)
    assert box.post(retry).status_code == 200
    result = read_check(box, "ok")
    assert result["count"] == 1 and "since" not in result and "reason" not in result


def stuck(box):
    """What a server that stopped in the middle of a check leaves behind."""
    with connection() as db:
        db.execute("""UPDATE mail_accounts SET read_check='{"state":"checking","started":"2026-01-01T00:00:00Z"}' WHERE id=%s""",
                   (box.id,))


def stands(box):
    return next(a for a in box.get("/api/inbox/accounts").json() if a["id"] == box.id)["read_check"]


@modern
def test_a_check_left_running_is_ended_by_the_next_read(box, gmail):
    stuck(box)
    box.list()
    assert stands(box)["state"] == "ok"
    stuck(box)
    gmail.limited = 403
    assert box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX").status_code == 502
    assert stands(box)["state"] == "failed"


@modern
def test_only_the_inbox_and_the_person_say_how_the_mailbox_stands(box, gmail):
    label = folder(box.get(f"/api/inbox/accounts/{box.id}/folders").json(), "Work/Projects")
    before = stands(box)
    gmail.limited, gmail.words = 403, dict(error=dict(message="This label is gone."))
    assert box.get(f"/api/inbox/accounts/{box.id}/messages", folder=label).status_code == 502
    assert stands(box) == before
    assert box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX").status_code == 502
    failed = stands(box)
    assert failed["reason"] == "Der Dienst hat abgelehnt: This label is gone." and failed["later"] is False, failed
    # A run hears no reason of the service, and what it hears does not replace hers.
    with pytest.raises(HTTPException):
        invoke(running(box.owner, box.user), "lumen_inbox_folders", dict(account_id=box.id))
    assert stands(box) == failed


@modern
def test_an_outage_reads_as_one(box, gmail):
    for gmail.limited in (500, True):
        assert box.get(f"/api/inbox/accounts/{box.id}/messages", folder="INBOX").status_code >= 429
        check = stands(box)
        assert check["reason"] == "Der Dienst antwortet gerade nicht." and check["later"] is True, check


@modern
def test_a_full_page_says_that_there_is_more(box, gmail):
    gmail.add("a", "t1", 1)
    gmail.add("b", "t2", 2)
    gmail.page = 1
    box.list()
    assert stands(box)["count"] == 1 and stands(box)["more"] is True
    gmail.page = 50
    box.list()
    assert stands(box)["count"] == 2 and stands(box)["more"] is False


@modern
def test_a_second_try_waits_for_the_first_instead_of_reporting_it(box, gmail):
    path = f"/api/inbox/read-checks/mail/{box.id}"
    gmail.fail = {"search_threads": "hold"}
    assert box.post(path).status_code == 200
    assert gmail.reached.wait(5)
    assert box.post(path).status_code == 200
    time.sleep(31)  # longer than a read waits for its turn
    assert stands(box)["state"] == "checking", stands(box)
    gmail.fail = {}
    gmail.go.set()
    read_check(box, "ok")
