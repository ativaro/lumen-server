#!/usr/bin/env python3
"""Narrow, real-Worker acceptance against a separately guarded synthetic fixture.

No worker tick, model stub, personal account, production origin or activation
shortcut is used. Fixture allocation and exact cleanup belong to the release
operator; this runner records every created ID before continuing.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import stat
import time
from urllib.parse import urlencode
from uuid import uuid4


def require(value, message):
    if not value:
        raise RuntimeError(message)


def private_write(path, value):
    path = Path(path)
    require(not path.is_symlink(), "Evidence may not be a symlink")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def node(kind, value="", title=None):
    return dict(id=uuid4().hex, kind=kind, title=title or kind,
                config=json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value)


def file_plan(folder, sample, title):
    source = dict(kind="file", ref=dict(kind="file", id=sample["id"],
                  revision=sample["version"], mode="reference"),
                  trigger=dict(kind="folder", folder_id=folder["id"], revision=folder["revision"],
                               event="created", recursive=False))
    condition = {"all": [dict(field="extension", op="equals", value="txt"),
                          {"any": [dict(field="text", op="contains", value="Lumen event"),
                                   dict(field="filename", op="starts_with", value="Lumen-Events-")]}]}
    return dict(version=3, nodes=[node("manual", source, "Wenn eine Datei ankommt"),
                node("condition", condition, "Und wenn sie passt"),
                node("approval", title="Ergebnis freigeben"), node("save_note", title, "Dann als Notiz sichern")])


def wait_for(fetch, predicate, *, label, timeout=55, interval=1):
    until = time.monotonic() + timeout
    while True:
        value = fetch()
        if predicate(value):
            return value
        if time.monotonic() >= until:
            raise RuntimeError("Timed out: " + label)
        time.sleep(min(interval, max(0, until - time.monotonic())))


class Acceptance:
    def __init__(self, fixture, output, roles=("owner_a", "mobile_a", "owner_b")):
        self.fixture, self.output = fixture, Path(output)
        require(not self.output.exists(), "Use fresh evidence; never replay a mutating acceptance")
        self.owner = fixture.client(roles[0])
        self.mobile = fixture.client(roles[1])
        self.other = fixture.client(roles[2]) if roles[2] else None
        self.result = dict(format="lumen-mobile-code-events-live-v1", passed=False,
                           run_id=uuid4().hex, created={}, checks=[])
        self.record()

    def record(self):
        private_write(self.output, self.result)

    def created(self, kind, row):
        require(row.get("id"), "Missing created ID")
        self.result["created"].setdefault(kind, []).append(str(row["id"]))
        self.record()
        return row

    def check(self, name, value=True):
        require(value, name)
        self.result["checks"].append(name)
        self.record()

    def upload(self, folder, name, text):
        boundary = "lumen-events-" + uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="folder_id"\r\n\r\n{folder["id"]}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="request_id"\r\n\r\n{uuid4()}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: text/plain\r\n\r\n{text}\r\n--{boundary}--\r\n').encode()
        return self.created("files", self.owner.request("/api/files", body, "POST",
                            content_type="multipart/form-data; boundary=" + boundary))

    def runs(self, entry):
        return self.mobile.request("/api/code-library/" + entry["id"] + "/block-runs")

    def run(self, entry, identity):
        rows = self.mobile.request("/api/code-library/" + entry["id"] + "/block-runs?selected=" + identity)
        return next(row for row in rows if row["id"] == identity)

    def trigger(self, entry, *, enabled, expected=200):
        base = "/api/code-library/" + entry["id"] + "/block-trigger"
        current = self.mobile.request(base)
        return self.mobile.request(base, dict(revision=entry["revision"],
                    trigger_revision=current["revision"], enabled=enabled), "PATCH", expected=expected)

    def action(self, entry, run, action, *, revision=None, expected=200):
        return self.mobile.request("/api/code-library/" + entry["id"] + "/block-runs/" + run["id"],
                    dict(revision=run["revision"] if revision is None else revision, action=action), "POST", expected=expected)

    def notes(self, title):
        return [row for row in self.owner.request("/api/documents?" + urlencode(dict(kind="note", q=title)))
                if row["title"] == title]

    def execute(self):
        self.fixture.guard()
        catalog = self.mobile.request("/api/code-library/event-catalog")
        self.check("Eight real trigger categories", {r["id"] for r in catalog["categories"]} ==
                   {"file", "message", "calendar", "project", "note", "service", "clock", "manual"})
        label = "Lumen-Events-" + self.result["run_id"]
        folder = self.created("folders", self.owner.request("/api/file-folders", dict(name=label, parent_id=None), "POST"))
        sample = self.upload(folder, label + "-sample.txt", "Lumen event: genuine sample")
        plan = file_plan(folder, sample, label)
        entry = self.created("entries", self.mobile.request("/api/code-library", dict(kind="automation", title=label,
                            definition=dict(flow=json.dumps(plan, ensure_ascii=False))), "POST"))
        base = "/api/code-library/" + entry["id"]
        self.other.request(base, expected=404)
        self.check("Foreign owner cannot see automation")
        self.trigger(entry, enabled=True, expected=409)
        self.check("Activation refuses untested saved revision")
        for flags, match in (({}, True), ({"extension": "pdf"}, False), ({"duplicate": True}, False), ({"own_change": True}, False)):
            explained = self.mobile.request(base + "/event-test", dict(revision=entry["revision"], mode="explain", event=flags), "POST")
            self.check("Explanation has no qualification or effects: " + (next(iter(flags)) if flags else "match"),
                       explained["qualified"] is False and explained["writes"] is False and explained["matched"] is match)
        self.trigger(entry, enabled=True, expected=409)
        self.check("Explanation cannot qualify activation")
        tested = self.mobile.request(base + "/event-test", dict(revision=entry["revision"], mode="run",
                                     idempotency_key=uuid4().hex), "POST")["run"]
        self.created("runs", tested)
        tested = wait_for(lambda: self.run(entry, tested["id"]), lambda r: r["state"] in ("waiting_approval", "completed", "failed"), label="real Worker test")
        if tested["state"] == "waiting_approval":
            self.action(entry, tested, "approve")
        tested = wait_for(lambda: self.run(entry, tested["id"]), lambda r: r["state"] in ("completed", "failed"), label="complete real test")
        self.check("Worker completes real test without creating a result", tested["state"] == "completed" and not self.notes(label))
        activated = self.trigger(entry, enabled=True)
        self.check("Exact full test qualifies activation", activated["enabled"] and activated["test_run_id"] == tested["id"])
        incoming = self.upload(folder, label + "-incoming.txt", "Lumen event: actual incoming content")
        live = wait_for(lambda: next((r for r in self.runs(entry) if not r["testing"]), None),
                        lambda r: r is not None and r["state"] in ("waiting_approval", "completed", "failed"), label="background event and approval")
        self.created("runs", live)
        self.check("Real incoming file reaches approval without client advancement", live["state"] == "waiting_approval" and
                   live["value"]["context"]["source_ref"]["id"] == incoming["id"] and not self.notes(label))
        notices = wait_for(lambda: self.mobile.request("/api/notifications")["items"],
            lambda rows: any(r.get("origin") == dict(kind="code_run", id=live["id"]) and r["kind"] == "decision" for r in rows), label="decision notice")
        decisions = [r for r in notices if r.get("origin") == dict(kind="code_run", id=live["id"]) and r["kind"] == "decision"]
        self.check("One decision notice per waiting run", len(decisions) == 1)
        notice = decisions[0]
        opened = self.mobile.request("/api/notifications/" + str(notice["id"]) + "/run")
        self.check("Notification opens exact run", opened["id"] == live["id"] and opened["entry_id"] == entry["id"])
        self.action(entry, live, "approve", revision=live["revision"] + 1, expected=409)
        self.check("Stale approval cannot authorize a write", not self.notes(label))
        self.action(entry, live, "approve")
        finished = wait_for(lambda: self.run(entry, live["id"]), lambda r: r["state"] in ("completed", "failed"), label="approved effect")
        notes = self.notes(label)
        self.check("Approved incoming content saved exactly once", finished["state"] == "completed" and len(notes) == 1 and
                   notes[0]["body"] == "Lumen event: actual incoming content")
        self.created("notes", notes[0])
        resolved = self.mobile.request("/api/notifications/" + str(notice["id"]))
        self.check("Completed decision is resolved", resolved["resolved"] is True)
        # One complete non-clock observation interval exposes cursor reprocessing.
        time.sleep(16)
        self.check("Polling the unchanged event does not duplicate effects", len([r for r in self.runs(entry) if not r["testing"]]) == 1 and len(self.notes(label)) == 1)
        edited = {key: entry[key] for key in ("kind", "title", "description", "definition", "project_id", "revision")}
        edited["title"] += " edited"
        changed = self.mobile.request(base, edited, "PUT")
        status = self.mobile.request(base + "/block-trigger")
        self.check("Saved edit pauses and invalidates the test", not status["enabled"] and status["test_run_id"] is None)
        self.trigger(changed, enabled=True, expected=409)
        self.fixture.guard()
        self.result["passed"] = True
        self.record()
        return dict(passed=True, checks=len(self.result["checks"]), evidence=str(self.output))


def seed_native(fixture, output, public_path):
    """Only own records in the existing synthetic simulator account; no profile edit."""
    require(not Path(public_path).exists(), "Never replace a native fixture binding")
    fixture.simulator_fixture()
    check = Acceptance(fixture, output, roles=("simulator_owner", "simulator_mobile", None))
    title = "Lumen Events QA " + check.result["run_id"]
    folder = check.created("folders", check.owner.request("/api/file-folders", dict(name=title, parent_id=None), "POST"))
    sample = check.upload(folder, "Lumen-Events-" + check.result["run_id"] + "-sample.txt", "Lumen event: native real sample")
    plan = file_plan(folder, sample, title)
    # Changing the text example must fail even though the filename is unchanged.
    plan["nodes"][1]["config"] = json.dumps({"all": [dict(field="text", op="contains", value="Lumen event"),
        {"any": [dict(field="extension", op="equals", value="txt"), dict(field="size", op="greater", value=0)]}]})
    entry = check.created("entries", check.mobile.request("/api/code-library", dict(kind="automation", title=title,
                    definition=dict(flow=json.dumps(plan, ensure_ascii=False))), "POST"))
    check.result.update(phase="native_seeded", title=title, entry_revision=entry["revision"], folder=folder, entry=entry)
    check.record()
    private_write(public_path, dict(origin="https://lumen-staging.example.com", simulator="F58534D2-C6C3-4CFE-900A-9EF5B38C4A52",
                  entryId=entry["id"], title=title, nonMatchingText="Dieser Text passt nicht."))
    fixture.guard()
    return dict(seeded=True, evidence=str(output), public_fixture=str(public_path))


def desktop_compatibility(fixture, output):
    """Existing native Code PKCE sessions A/B; only fresh fixture devices change."""
    check = Acceptance(fixture, output)
    first, second = fixture.client("desktop_a"), fixture.client("desktop_b")
    label = "Lumen-Events-Desktop-" + check.result["run_id"]
    entry = check.created("entries", check.mobile.request("/api/code-library", dict(kind="automation", title=label,
          definition=dict(flow=json.dumps(dict(version=3,nodes=[node("manual",dict(kind="text",text="Synthetic compatibility input")),node("notify")])))), "POST"))
    base = "/api/code-library/" + entry["id"]
    for role, client in (("A", first), ("B", second)):
        observed = client.request(base)
        check.check("Native Code " + role + " reads saved mobile v3 unchanged", observed["definition"] == entry["definition"])
        check.check("Native Code " + role + " reads actual run history", client.request(base + "/block-runs") == [])
    routine = check.created("routines", check.mobile.request("/api/routines", dict(name=label,kind="assistant",prompt="Synthetic compatibility only"), "POST"))
    check.check("Routine is initially paused", routine["enabled"] is False)
    linked = check.created("entries", check.mobile.request("/api/code-library", dict(kind="automation",title=label + " routine",
                           definition=dict(routine_id=routine["id"],editor="routine")), "POST"))
    for role, client in (("A", first), ("B", second)):
        value = client.request("/api/code-library/" + linked["id"])
        check.check("Native Code " + role + " retains separate routine editor", value["editor"] == "routine" and value["definition"]["routine_id"] == routine["id"])
    own = fixture.state["devices"]["desktop_a"]
    devices = check.owner.request("/api/devices")
    current = next(row for row in devices if row["id"] == own)
    require(current["name"].startswith("CodeEvents-") and current["kind"] == "desktop" and not current["revoked"], "Only fresh own Desktop A may be revoked")
    check.owner.request("/api/devices/" + own + "/permissions", dict(capabilities=[v for v in current["capabilities"] if v != "code"],protocol=1), "PUT")
    first.request(base, expected=403)
    check.check("Revoked native A cannot reuse its Code session")
    check.check("Independent native B remains authorized", second.request(base)["id"] == entry["id"])
    check.check("Mobile keeps its independent Code grant", check.mobile.request(base)["id"] == entry["id"])
    fixture.guard()
    check.result["passed"] = True
    check.record()
    return dict(passed=True,checks=len(check.result["checks"]),evidence=str(output),scope="native-session-api; no desktop GUI claim")


def real_creation_suggestion(fixture, output):
    """Exercise the real configured model with a synthetic goal and no data access."""
    check = Acceptance(fixture, output)
    task = check.created("tasks", check.mobile.request("/api/code-library/creation-plan", dict(
        goal="Ich möchte jeden Montag einen kurzen Überblick meiner Projektaufgaben erhalten. Schlage mir einen passenden Helfer vor; lege noch nichts an.",
        idempotency_key=uuid4().hex), "POST"))
    current = wait_for(lambda: check.mobile.request("/api/tasks/" + task["id"]),
                       lambda r: r["state"] in ("completed","failed","cancelled","interrupted"),
                       label="real configured model suggestion",timeout=90)
    check.check("Real model creation-plan task completes", current["state"] == "completed")
    proposal = check.mobile.request("/api/code-library/creation-plan/" + task["id"])
    check.check("Validated real suggestion names a supported dedicated editor", proposal["kind"] in ("automation","tool","app","code")
                and bool(proposal["title"].strip()) and bool(proposal["reason"].strip()) and bool(proposal["checks"]))
    check.check("Suggestion does not create or activate Code entries", check.mobile.request("/api/code-library")["items"] == [])
    fixture.guard()
    check.result["passed"] = True
    check.result["suggested_kind"] = proposal["kind"]
    check.record()
    return dict(passed=True,checks=len(check.result["checks"]),evidence=str(output),real_model=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--native-seed", type=Path, help="Public native fixture destination; creates only scoped simulator records")
    parser.add_argument("--desktop-compat", action="store_true", help="Existing native Code A/B sessions and paused routine contract")
    parser.add_argument("--creation", action="store_true", help="Real configured model suggestion with synthetic goal; run before entry fixtures")
    args = parser.parse_args()
    require(not args.fixture.is_symlink() and stat.S_IMODE(args.fixture.stat().st_mode) == 0o600, "Private fixture file must be mode 0600")
    helper = Path(__file__).resolve().parents[2] / "release/staging_fixture.py"
    spec = importlib.util.spec_from_file_location("code_event_staging_fixture", helper)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fixture = module.Fixture.load(args.fixture, args.receipt, args.receipt_sha256)
    require(sum(bool(v) for v in (args.native_seed,args.desktop_compat,args.creation)) <= 1, "Choose one explicit acceptance flow")
    if args.native_seed:result = seed_native(fixture, args.output, args.native_seed)
    elif args.desktop_compat:result = desktop_compatibility(fixture, args.output)
    elif args.creation:result = real_creation_suggestion(fixture, args.output)
    else:result = Acceptance(fixture, args.output).execute()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
