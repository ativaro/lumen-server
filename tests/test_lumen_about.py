"""`lumen_about` (`rust/src/about.rs`) and the failure reason in `lumen_tasks_list`: Lumen looks
itself up from the sources its apps use, only for the asking person, never a secret."""
import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database import connection
from native_worker import running_task, tool
from service_keys import service_cipher, store_provider
from test_account_sync import share
from test_auth import account

ROOT = Path(__file__).resolve().parents[1]
ABOUT = json.loads((ROOT / "server/lumen_about.json").read_text())
WEB = ROOT / "web/src"
LIMITED = re.search(r'pub\(crate\) const LIMITED: &str = "([^"]+)"', (ROOT / "rust/src/taskexec_engine.rs").read_text())[1]


def test_every_app_and_settings_section_of_the_interface_is_described():
    """A new page or Settings area without an entry in the shared description fails here."""
    pages = set(re.findall(r'page\s*===\s*"([a-z-]+)"', (WEB / "main.tsx").read_text())) - {"missing"}
    assert pages == {app["id"] for app in ABOUT["apps"]}
    settings = (WEB / "settings.tsx").read_text()
    cases = set(re.findall(r'case "([a-z-]+)":', settings))
    icons = dict(re.findall(r'^  "([a-z-]+)": "([a-z-]+)",$', settings[settings.index("const icons"):], re.M))
    assert cases == set(icons) == {item["id"] for item in ABOUT["settings"]["sections"]}
    for name in icons.values():
        assert (WEB.parent / "public/app-icons/ui" / f"lumen-{name}.svg").is_file()
    # The web reads the same file instead of its own lists.
    for name in ("app-navigation.tsx", "app-routes.ts", "dashboard.tsx", "settings.tsx", "memory-search.tsx", "server-updates.tsx"):
        assert '"../../server/lumen_about.json"' in (WEB / name).read_text(), name
    assert "const apps = [" not in (WEB / "dashboard.tsx").read_text()
    assert set(ABOUT["search_modes"]) >= {"not_installed", "ready", "hybrid", "indexing", "unavailable", "unknown"}
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    assert "enum" not in contract["lumen_app_diagnose"]["inputSchema"]["properties"]["app"]
    about = contract["lumen_about"]
    assert about["native"] and not about["writes"] and not about["private"]
    for entry in ABOUT["news"]:
        # `text` is English; newer entries carry the same in German as `de`. The Updates page and „Über Lumen“ show the list.
        assert set(entry) - {"de"} == {"date", "stage", "text"}, entry["stage"]
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", entry["date"]) and entry["stage"] and 1 <= entry["text"].count(".") <= 3
        assert "de" not in entry or 1 <= entry["de"].count(".") <= 3, entry["stage"]
        # A German entry (say from a merged branch) shows here; quoted German interface labels are allowed.
        assert not re.search(r"(?i)\b(und|nicht|ist|du|jetzt|wenn|kann|für|dein\w*)\b", re.sub("„[^“]*“", "", entry["text"])), entry["stage"]
    assert len({entry["stage"] for entry in ABOUT["news"]}) == len(ABOUT["news"])  # the page keys its list by stage
    # From stufe2-20261223 on every new entry is written in both languages: no gap from the newest one down.
    german = [("de" in entry) for entry in ABOUT["news"]]
    assert sum(german) >= 10 and german == sorted(german, reverse=True)


def test_the_chat_entry_claims_only_what_already_holds():
    """The apps on the devices show the chat after their own update; the server gives their devices the right."""
    entry, = [entry for entry in ABOUT["news"] if entry["stage"] == "chat-meet-20261217"]
    assert all(said in entry["text"] for said in ("pinned chats", "New from here", "reactions", "right “Chat & Meet”",
                                                    "only after their own update"))
    assert "now sent" not in entry["text"] and "promptly" not in entry["text"]


def test_sender_known_is_claimed_only_of_mails():
    """Only a mail's address is checked: a person named in a conversation is „bekannt“ by name alone
    (`test_infrastructure_wishes.py`), and what she typed for someone else is that person's, not hers."""
    for entry in ABOUT["news"]:
        if "“Sender known”" in entry["text"]:
            assert "from a mail" in entry["text"] and "aus einer Mail" in entry["de"], entry["stage"]


def test_a_new_language_is_told_with_the_button_of_a_photo_read_before():
    """Such a photo has its text already, so its button says „again“ (`photo-text.tsx`)."""
    for entry in ABOUT["news"]:
        if "“Recognize text" in entry["text"]:
            assert "“Recognize text again”" in entry["text"] and "„Text erneut erkennen“" in entry["de"], entry["stage"]


def test_every_tile_of_all_apps_has_one_short_sentence_in_both_languages():
    """A long description belongs in `detail`: in `text` it pulls the grid of „Alle Apps“ apart, and without
    an English entry the English interface shows it in German."""
    english = json.loads((WEB / "en.json").read_text())
    for key in ABOUT["catalog"] + ABOUT["catalog_full"]:
        text = next(app for app in ABOUT["apps"] if app["id"] == key)["text"]
        assert len(text) <= 90 and text in english and len(english[text]) <= 90, key


def test_the_languages_of_scans_are_found_where_they_are_set():
    """Lumen names ways from this file only, and the settings search looks through the same words."""
    general, = [item for item in ABOUT["settings"]["sections"] if item["id"] == "general"]
    english = json.loads((WEB / "en.json").read_text())
    assert all(word in general["keywords"].split() for word in ("Scans", "Fotos", "Texterkennung", "OCR"))
    assert "Scans" in general["description"] and "scans" in english[general["description"]]
    assert "OCR" in english[general["keywords"]]


def test_invitation_page_is_first_in_administration_and_stays_admin_only():
    settings = ABOUT["settings"]
    group = next(group for group in settings["groups"] if group["id"] == "admin")
    assert group["title"] == "Verwaltung" and group["sections"][0] == "administration"
    page = next(item for item in settings["sections"] if item["id"] == "administration")
    assert page["scope"] == "server"
    assert page["title"] == "Einladungen und System"


def test_settings_links_are_not_sections():
    settings = ABOUT["settings"]
    assert len(settings["sections"]) == 27
    assert [s["scope"] for s in settings["sections"] if s["id"] == "remote"] == ["server"]
    assert [g["id"] for g in settings["groups"] if "remote" in g["sections"]] == ["admin"]
    assert sum(item["scope"] != "server" for item in settings["sections"]) == 18
    assert [(link["after"], link["title"], link["href"]) for link in settings["links"]] == [
        ("permissions", "Mail und Kalender", "/?app=inbox&area=accounts"),
        ("permissions", "Inbox-Einstellungen", "/?app=inbox&area=preferences"),
        ("usage", "Gerätesicherungen", "/?app=backups"),
    ]


def section(task, name):
    return tool(task, "lumen_about", {"section": name})


def test_sections_come_from_the_real_sources_for_the_caller_only(isolated_database, monkeypatch):
    owner, user = account()
    other, stranger = account()
    store_provider(user["id"], dict(provider="fixture", model="fixture/model-a", model_name="Modell A",
                                    api_key="must-not-leak-key", base_url="https://private.example"))
    store_provider(stranger["id"], dict(provider="foreign", model="foreign/model-z", api_key="foreign-key"))
    owner.put("/api/memory/preferences", json=dict(enabled=True, learn=False, solutions=True, automatic=False, revision=0)).raise_for_status()
    mine = owner.post("/api/devices", json=dict(name="Mein Desktop", capabilities=["desktop"])).json()
    other.post("/api/devices", json=dict(name="Fremder Desktop", capabilities=["desktop"])).raise_for_status()
    with connection() as db:
        for person, title in ((user, "Mein Wiki"), (stranger, "Fremdes Wiki")):
            row = db.execute("INSERT INTO service_access(id,user_id,title,origin,config_cipher,data_owner) VALUES(%s,%s,%s,'https://wiki.example.invalid','-',%s) "
                             "RETURNING to_jsonb(service_access)||jsonb_build_object('data_owner',lumen_data_key(data_owner)) AS row",
                             (uuid4(), person["id"], title, person["data_owner"])).fetchone()["row"]
            cfg = {key: row[key] for key in ("id", "user_id", "data_owner", "revision", "origin")}
            cfg |= dict(kind="http", token_secret="synthetic-service-secret", operations=[])
            db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s",
                       (service_cipher().encrypt(json.dumps(cfg).encode()).decode(), row["id"]))
    task = running_task(user)
    assert section(task, "lumen")["what"] == ABOUT["what"]
    apps = section(task, "apps")["apps"]
    assert [row["name"] for row in apps] == [app["name"] for app in ABOUT["apps"]]
    assert next(row for row in apps if row["name"] == "Inbox")["url"].endswith("/?app=inbox")
    assert [row["text"] for row in apps] == [app.get("detail", app["text"]) for app in ABOUT["apps"]]  # the whole description
    titles = [row["title"] for row in section(task, "settings")["sections"]]
    assert "Gedächtnis und Lernen" in titles and "Serverupdates" not in titles  # no administrator
    version = section(task, "version")
    assert version["installed"]["stage"] == ABOUT["news"][0]["stage"] and version["news"][0] == {key: ABOUT["news"][0][key] for key in ("date", "stage", "text")}  # Lumen reads the English list
    assert version["license"] == "AGPL-3.0"
    assert section(task, "limits")["limits"] == ABOUT["limits"]

    state = section(task, "account")
    assert state["model"] == {"configured": True, "provider": "fixture", "model": "fixture/model-a", "name": "Modell A"}
    assert state["memory"]["enabled"] is True and state["memory"]["setting"] == "Einstellungen → Gedächtnis und Lernen"
    assert state["search"]["setting"] == "Einstellungen → Bedeutungssuche"
    assert "automatic" not in state["memory"]
    assert state["search"]["mode"] in ABOUT["search_modes"] and state["search"]["text"] == ABOUT["search_modes"][state["search"]["mode"]]
    assert [d["name"] for d in state["devices"]] == ["Mein Desktop"] and mine["id"] not in json.dumps(state)
    assert state["services"] == [{"name": "Mein Wiki", "kind": "Dienstzugang"}]
    assert state["provider_limit"] is None
    text = json.dumps(state)
    for secret in ("must-not-leak-key", "private.example", "synthetic-service-secret", "wiki.example.invalid",
                   "foreign", "Fremder Desktop", "Fremdes Wiki", mine.get("token", "-")):
        assert secret not in text, secret

    owner.put("/api/memory/preferences", json=dict(enabled=False, learn=False, solutions=True, automatic=False, revision=1)).raise_for_status()
    assert section(task, "account")["memory"]["enabled"] is False
    with pytest.raises(HTTPException):
        section(task, "everything")


def test_account_needs_a_personal_conversation(isolated_database):
    _, user = account()
    _, member = account()
    shared = running_task(user, data_owner=share(user, member, "editor"))
    assert section(shared, "apps")["apps"]
    with pytest.raises(HTTPException) as refused:
        section(shared, "account")
    assert "persönlichen Gespräch" in str(refused.value.detail)


def test_own_failure_reason_is_readable_and_a_foreign_one_is_not(isolated_database):
    _, user = account()
    _, member = account()
    project = share(user, member, "editor")
    with connection() as db:
        mine = running_task(user)
        db.execute("UPDATE tasks SET state='failed',error=%s,engine_trace=%s WHERE id=%s",
                   (LIMITED, json.dumps({"provider": {"state": "refused", "quote": "Too Many Requests sk-live-secret"}}), mine["id"]))
        # A failed run of another member in the shared project the caller can see.
        theirs = running_task(member, data_owner=project)
        db.execute("UPDATE tasks SET state='failed',error='Fremder Grund' WHERE id=%s", (theirs["id"],))
    task = running_task(user, data_owner=project)
    rows = {row["id"]: row for row in tool(task, "lumen_tasks_list", {})}
    assert str(theirs["id"]) in rows and "error" not in rows[str(theirs["id"])]
    personal = {row["id"]: row for row in tool(running_task(user), "lumen_tasks_list", {})}
    assert personal[str(mine["id"])]["error"] == LIMITED and personal[str(mine["id"])]["provider_refused"] is True
    assert "sk-live-secret" not in json.dumps(personal) and "Fremder Grund" not in json.dumps(personal)
    limit = section(running_task(user), "account")["provider_limit"]
    assert limit["state"] == "refused" and limit["text"] == LIMITED and "sk-live" not in json.dumps(limit)
    # A later run that found no AI set up is no limit of a provider.
    with connection() as db:
        unset = running_task(user)
        db.execute("UPDATE tasks SET state='failed',error='unset',engine_trace=%s,updated=now()+interval '1 second' WHERE id=%s",
                   (json.dumps({"provider": {"state": "setup"}}), unset["id"]))
    assert section(running_task(user), "account")["provider_limit"]["state"] == "refused"


def test_provider_limit_before_the_settings_rename_is_still_found(isolated_database):
    _, user = account()
    task = running_task(user)
    old = LIMITED.replace("KI und Modelle", "KI & Modelle")
    assert old != LIMITED
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',error=%s,engine_trace='{}' WHERE id=%s", (old, task["id"]))
    limit = section(running_task(user), "account")["provider_limit"]
    assert limit["state"] == "refused" and limit["text"] == LIMITED
