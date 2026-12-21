"""Lumen Bookmarks (`rust/src/bookmarks.rs`): the person's bookmarks, whether their addresses answer, and Lumen's two tools.

The services are synthetic and listen on this machine's own address, never on loopback: the server asks nothing at itself.
Only the administration's bookmarks are asked anywhere; every other account's only at an approved service target.
"""
import hashlib
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from test_auth import account
from test_infrastructure import local_address
from test_rust_service_origins import administrator
from test_tool_rights import names, refused, routine_task

PAGE = "/api/bookmarks"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"
SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>'


@pytest.fixture
def service(tmp_path):
    """One web service over HTTP and over HTTPS with a self-signed certificate; it keeps what was asked of it."""
    host, asked, pages = local_address(), [], {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            asked.append((self.command, self.path, {key.lower() for key in self.headers}))
            status, location = {"/broken": (503, None), "/private": (401, None), "/moved": (302, "/"), "/favicon.ico": (404, None),
                                "/away": (302, "https://elsewhere.example/")}.get(self.path, (200, None))
            kind, body = "text/html", b"<!doctype html><html><head><title>Synthetic NAS</title></head></html>" if status == 200 else b""
            if self.path in pages:
                status, location, (kind, body) = 200, None, pages[self.path]
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    certificate, key = tmp_path / "certificate.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(certificate),
                    "-days", "1", "-subj", "/CN=Synthetic self-signed"], check=True, capture_output=True)
    servers = []
    for tls in (False, True):
        server = ThreadingHTTPServer((host, 0), Handler)
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)

    def stop():
        for server in servers:
            server.shutdown()
            server.server_close()
        servers.clear()

    plain, secure = (server.server_address[1] for server in servers)
    yield SimpleNamespace(http=f"http://{host}:{plain}", https=f"https://{host}:{secure}", asked=asked, pages=pages, stop=stop,
                          pin="SHA256:" + hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate.read_text())).hexdigest())
    stop()


def saved(client, *tiles, status=200):
    response = client.post(PAGE, json=dict(tiles=list(tiles)))
    assert response.status_code == status, response.text
    return response.json().get("tiles", response.json())


def page(client):
    return client.get(PAGE).json()


def checked(client):
    response = client.post(PAGE + "/check", json={})
    assert response.status_code == 200, response.text
    return {tile["name"]: tile for tile in response.json()["tiles"]}


def test_a_tile_is_created_changed_and_trashed_by_its_person_only(isolated_database):
    owner, _ = account()
    other, _ = account()
    assert page(owner) == dict(tiles=[], trash=[])
    kitchen, = saved(owner, dict(url="https://kochkiste.example", group="  Zuhause "))
    assert (kitchen["name"], kitchen["url"], kitchen["group"], kitchen["state"], kitchen["note"], kitchen["noted"]) == (
        "Kochkiste", "https://kochkiste.example/", "Zuhause", "unchecked", "", None)
    plain, = saved(owner, dict(url="http://192.0.2.7:8080/#/start", name="Zähler"))
    assert (plain["name"], plain["url"], plain["group"]) == ("Zähler", "http://192.0.2.7:8080/#/start", "")
    assert saved(owner, dict(url="http://192.0.2.8"))[0]["name"] == "192.0.2.8"
    # Only what a change names changes; a sentence carries the time it was written.
    renamed, = saved(owner, dict(id=kitchen["id"], name="Rezepte", note=" Heute Suppe.\nMorgen nicht. "))
    assert (renamed["name"], renamed["url"], renamed["group"], renamed["note"]) == ("Rezepte", kitchen["url"], "Zuhause", "Heute Suppe. Morgen nicht.")
    assert renamed["noted"] and saved(owner, dict(id=kitchen["id"], note=""))[0]["noted"] is None
    assert [tile["id"] for tile in page(owner)["tiles"]][:2] == [kitchen["id"], plain["id"]]
    # The trash keeps the tile and gives it back.
    saved(owner, dict(id=plain["id"], trashed=True))
    now = page(owner)
    assert plain["id"] not in [tile["id"] for tile in now["tiles"]] and [tile["id"] for tile in now["trash"]] == [plain["id"]]
    assert saved(owner, dict(id=plain["id"], trashed=False))[0]["trashed"] is False and page(owner)["trash"] == []
    # Another account sees nothing and reaches nothing.
    assert page(other) == dict(tiles=[], trash=[])
    saved(other, dict(id=kitchen["id"], name="Meins"), status=404)
    assert page(owner)["tiles"][0]["name"] == "Rezepte"


def test_a_call_saves_all_of_at_most_fifty_tiles_or_none(isolated_database):
    owner, _ = account()
    good = dict(url="https://gut.example")
    for wrong in (dict(url="javascript:alert(1)"), dict(url="ftp://dateien.example"), dict(url="https://anna:geheim@dienst.example"),
                  dict(url="https://anna@dienst.example"), dict(url="dienst.example"), dict(url=""), dict(name="Ohne Adresse"),
                  dict(url="https://a.example", name="x" * 81), dict(url="https://a.example", note="x" * 301),
                  dict(url="https://a.example", group="x" * 41), dict(url="https://a.example", position=-1)):
        assert owner.post(PAGE, json=dict(tiles=[good, wrong])).status_code in (400, 422), wrong
    for wrong in ([], [good] * 51):
        assert owner.post(PAGE, json=dict(tiles=wrong)).status_code in (400, 422)
    assert owner.post(PAGE, json=dict(tiles=[dict(good, colour="red")])).status_code in (400, 422)
    assert page(owner)["tiles"] == []
    assert len(saved(owner, *[dict(url=f"https://dienst-{n}.example", position=n) for n in range(50)])) == 50
    assert [tile["name"] for tile in page(owner)["tiles"]][:3] == ["Dienst-0", "Dienst-1", "Dienst-2"]


def test_an_address_is_asked_only_on_demand_without_a_login_and_says_what_answers(isolated_database, service):
    owner, _ = administrator()
    wanted = {"Plain": service.http + "/", "Secure": service.https + "/", "Broken": service.http + "/broken",
              "Private": service.http + "/private", "Moved": service.http + "/moved", "Away": service.http + "/away",
              "Itself": "http://127.0.0.1:" + service.http.rsplit(":", 1)[1], "Unknown": "http://kein-name.invalid"}
    tiles = {tile["name"]: tile for tile in saved(owner, *[dict(url=url, name=name) for name, url in wanted.items()])}
    page(owner)
    assert service.asked == [], "saving and opening the list asks nothing"
    now = checked(owner)
    assert {name: tile["state"] for name, tile in now.items()} == dict(
        Plain="answers", Secure="silent", Broken="silent", Private="answers", Moved="answers", Away="answers",
        Itself="unchecked", Unknown="unchecked")
    assert (now["Plain"]["title"], now["Secure"]["title"], now["Moved"]["title"]) == ("Synthetic NAS", "", "Synthetic NAS")
    assert now["Away"]["title"] == "" and now["Plain"]["checked"] and now["Broken"]["checked"]
    # One GET without a credential; a redirect is followed only on the same host, and the server never asks itself.
    assert {method for method, _, _ in service.asked} == {"GET"}
    assert not any({"authorization", "cookie", "proxy-authorization"} & headers for _, _, headers in service.asked)
    # The four that answer and have no logo are asked for one; this service offers none.
    assert sorted(path for _, path, _ in service.asked) == ["/", "/", "/away", "/broken"] + ["/favicon.ico"] * 4 + ["/moved", "/private"]
    # The state is kept; a new address starts unchecked again.
    assert {tile["name"]: tile["state"] for tile in page(owner)["tiles"]}["Plain"] == "answers"
    changed, = saved(owner, dict(id=tiles["Plain"]["id"], url="https://neu.example"))
    assert (changed["state"], changed["title"], changed["checked"]) == ("unchecked", "", None)
    # A tile in the trash is not asked; a service that is switched off does not answer.
    saved(owner, dict(id=tiles["Secure"]["id"], trashed=True))
    service.stop()
    service.asked.clear()
    now = checked(owner)
    assert "Secure" not in now and now["Moved"]["state"] == "silent" and now["Moved"]["title"] == ""


def linking(*links):
    """A start page that names these icons."""
    return "text/html", ("<!doctype html><html><head><title>Synthetic NAS</title>" + "".join(f"<link {link}>" for link in links) + "</head></html>").encode()


def logo(client, tile):
    return client.get(f"{PAGE}/{tile['id']}/logo")


def paths(service):
    """What was asked since the last look, in order."""
    seen = [path for _, path, _ in service.asked]
    service.asked.clear()
    return seen


def test_the_logo_comes_from_the_service_itself_the_vector_image_first_then_the_largest(isolated_database, service):
    owner, _ = administrator()
    service.pages.update({
        "/vector": linking('rel="icon" sizes="512x512" href="/large.png"', 'rel="icon" type="image/svg+xml" href="/mark.svg"'),
        "/sized": linking('rel="shortcut icon" sizes="32x32" href="/small.png"', 'rel="apple-touch-icon" href="/touch.png"',
                          'rel="icon" href="https://logos.example/cdn.svg"'),
        "/bare": linking(), "/mark.svg": ("image/svg+xml", SVG), "/large.png": ("image/png", PNG + b"large"),
        "/touch.png": ("image/png", PNG + b"touch"), "/small.png": ("image/png", PNG + b"small")})
    wanted = dict(Vector=("/vector", "image/svg+xml", SVG, "/mark.svg"), Sized=("/sized", "image/png", PNG + b"touch", "/touch.png"))
    for name, (path, kind, body, source) in wanted.items():
        tile, = saved(owner, dict(url=service.http + path, name=name))
        assert tile["logo"] is False and logo(owner, tile).status_code == 404
        assert checked(owner)[name]["logo"] is True
        assert paths(service)[-2:] == [path, source]
        answer = logo(owner, tile)
        assert (answer.status_code, answer.content, answer.headers["content-type"]) == (200, body, kind)
        assert answer.headers["x-content-type-options"] == "nosniff" and answer.headers["cache-control"] == "no-store"
        assert answer.headers["content-security-policy"] == "default-src 'none'; sandbox"
        saved(owner, dict(id=tile["id"], trashed=True))
    # A page that names none: `/favicon.ico`, served as what its bytes are.
    service.pages["/favicon.ico"] = ("image/x-icon", PNG + b"favicon")
    tile, = saved(owner, dict(url=service.http + "/bare", name="Bare"))
    assert checked(owner)["Bare"]["logo"] is True
    assert paths(service) == ["/bare", "/favicon.ico"]
    assert (logo(owner, tile).content, logo(owner, tile).headers["content-type"]) == (PNG + b"favicon", "image/png")


def test_what_is_no_image_too_large_or_elsewhere_leaves_the_first_letter(isolated_database, service):
    owner, _ = administrator()
    huge = ("image/png", PNG + b"0" * (512 * 1024))
    service.pages.update({
        "/wrong": linking('rel="icon" sizes="64x64" href="/huge.png"', 'rel="icon" sizes="48x48" href="/page.png"', 'rel="icon" href="/text.png"'),
        "/second": linking('rel="icon" sizes="64x64" href="/huge.png"', 'rel="icon" href="/good.png"'),
        "/moved-away": linking('rel="icon" href="/away"'),
        "/huge.png": huge, "/page.png": ("image/png", b"<!doctype html><title>Anmeldung</title>"),
        "/text.png": ("text/html", PNG), "/good.png": ("image/png", PNG)})
    saved(owner, dict(url=service.http + "/wrong", name="Wrong"), dict(url=service.http + "/moved-away", name="Away"),
          dict(url=service.http + "/bare", name="None"))
    now = checked(owner)
    assert {name: (tile["state"], tile["logo"]) for name, tile in now.items()} == {name: ("answers", False) for name in ("Wrong", "Away", "None")}
    assert all(logo(owner, tile).status_code == 404 for tile in now.values())
    assert sorted(paths(service)) == sorted(["/wrong", "/huge.png", "/page.png", "/text.png", "/moved-away", "/away", "/bare"] + ["/favicon.ico"] * 3)
    # A candidate that is too large gives way to the next one.
    tile, = saved(owner, dict(url=service.http + "/second", name="Second"))
    assert checked(owner)["Second"]["logo"] is True and logo(owner, tile).content == PNG


def test_a_logo_is_fetched_once_goes_with_the_address_and_only_its_person_gets_it(isolated_database, service):
    owner, user = administrator()
    other, _ = account()
    tile, = saved(owner, dict(url=service.http, name="Speicher"))
    assert checked(owner)["Speicher"]["logo"] is False and paths(service) == ["/", "/favicon.ico"]
    # Without one the next check tries again; Lumen's read is such a check.
    service.pages["/favicon.ico"] = ("image/vnd.microsoft.icon", b"\0\0\1\0\1\0synthetic")
    assert tool_dispatch.invoke(native_worker.running_task(user), "lumen_bookmarks_read", {})["tiles"][0]["logo"] is True
    assert paths(service) == ["/", "/favicon.ico"] and logo(owner, tile).headers["content-type"] == "image/x-icon"
    assert checked(owner)["Speicher"]["logo"] is True and paths(service) == ["/"], "a logo that is there is not asked again"
    # Another account and nobody get nothing.
    assert logo(other, tile).status_code == 404
    owner_cookies = dict(owner.cookies)
    owner.cookies.clear()
    assert logo(owner, tile).status_code == 401
    owner.cookies.update(owner_cookies)
    # Renaming keeps it; a new address drops it until that address is checked.
    assert saved(owner, dict(id=tile["id"], name="Ablage"))[0]["logo"] is True
    assert saved(owner, dict(id=tile["id"], url=service.http + "/changed"))[0]["logo"] is False and logo(owner, tile).status_code == 404
    # A service that is switched off keeps the logo it showed.
    assert checked(owner)["Ablage"]["logo"] is True
    service.stop()
    assert (checked(owner)["Ablage"]["state"], logo(owner, tile).status_code) == ("silent", 200)


def test_who_may_not_be_asked_is_not_asked_for_a_logo(isolated_database, service, monkeypatch):
    owner, user = account()
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", service.https)
    # The approved page names an image on the same host that is not an approved target.
    service.pages.update({"/start": linking(f'rel="icon" href="{service.http}/mark.png"'),
                          "/mark.png": ("image/png", PNG), "/favicon.ico": ("image/png", PNG + b"approved")})
    saved(owner, dict(url=service.http + "/start", name="Plain"))
    assert checked(owner)["Plain"]["logo"] is False and paths(service) == []
    tile, = saved(owner, dict(url=service.https + "/start", name="Secure"))
    assert checked(owner)["Secure"]["state"] == "silent" and paths(service) == []
    # Only this person's linked service at the identical HTTPS origin supplies a pin.
    from test_infrastructure import service_access
    access = service_access(owner, SimpleNamespace(origin=service.https))
    target = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO infrastructure_systems(id,user_id,service_id,name,kind,pin) "
                   "VALUES(%s,%s,%s,'Fixture','server',%s)", (target, user["id"], access["id"], "SHA256:" + "0" * 64))
    saved(owner, dict(id=tile["id"], system=target))
    assert checked(owner)["Secure"]["state"] == "silent" and paths(service) == []
    with connection() as db:
        db.execute("UPDATE infrastructure_systems SET pin=%s WHERE id=%s", (service.pin, target))
    assert checked(owner)["Secure"]["logo"] is True and paths(service) == ["/start", "/favicon.ico"]
    assert logo(owner, tile).content == PNG + b"approved"


def told(user):
    """The state of each tile as Lumen reads it in a conversation, by name."""
    return {tile["name"]: tile["state"] for tile in tool_dispatch.invoke(native_worker.running_task(user), "lumen_bookmarks_read", {})["tiles"]}


def test_the_administrations_tiles_are_asked_without_a_listed_target(isolated_database, service):
    owner, user = administrator()
    saved(owner, dict(url=service.http, name="Plain"), dict(url=service.https, name="Secure"))
    assert {name: tile["state"] for name, tile in checked(owner).items()} == dict(Plain="answers", Secure="silent")
    assert told(user) == dict(Plain="answers", Secure="silent")
    assert len(service.asked) == 4, "only the HTTP tile gets a page and icon request"


def test_every_other_account_is_asked_only_at_an_approved_service_target(isolated_database, service, monkeypatch):
    owner, user = account()
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", service.https)  # a target the host manages
    saved(owner, dict(url=service.http + "/private", name="Plain"), dict(url=service.https + "/moved", name="Secure"))

    def approve(purpose):
        with connection() as db:
            db.execute("DELETE FROM service_origins")
            if purpose:
                db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,%s)", (service.http, user["id"], purpose))

    # Neither listed nor listed for the models: not asked at all, on the open page and when Lumen reads.
    for purpose in (None, "provider"):
        approve(purpose)
        service.asked.clear()
        assert {name: tile["state"] for name, tile in checked(owner).items()} == dict(Plain="unchecked", Secure="silent"), purpose
        assert told(user) == dict(Plain="unchecked", Secure="silent"), purpose
        # Origin approval alone does not authenticate a self-signed certificate.
        assert sorted(path for _, path, _ in service.asked) == [], purpose
    approve("service")  # the administration approves the target
    assert checked(owner)["Plain"]["state"] == "answers" and told(user)["Plain"] == "answers"
    approve(None)  # and takes it back: what was seen before is not shown as current
    now = checked(owner)["Plain"]
    assert (now["state"], now["title"], now["checked"]) == ("unchecked", "", None)


def test_lumen_fills_and_reads_the_page_in_a_conversation(isolated_database, service):
    owner, user = administrator()
    chat = native_worker.running_task(user)
    assert {"lumen_bookmarks_read", "lumen_bookmarks_save"} <= names(chat)
    done = tool_dispatch.invoke(chat, "lumen_bookmarks_save", dict(tiles=[
        dict(url=service.http, name="Speicher", group="Technik"), dict(url=service.https, group="Technik", note="Alles ruhig.")]))
    assert [tile["name"] for tile in done["tiles"]] == ["Speicher", service.https.split("//")[1].split(":")[0]]
    assert service.asked == [], "saving asks nothing"
    read = tool_dispatch.invoke(chat, "lumen_bookmarks_read", {})["tiles"]
    assert [(tile["name"], tile["group"], tile["state"], tile["title"]) for tile in read][0] == ("Speicher", "Technik", "unchecked", "")
    assert read[1]["note"] == "Alles ruhig." and read[1]["noted"] and read[0]["checked"] is None
    assert service.asked == []
    saved(owner, dict(id=read[0]["id"], url=service.http))
    assert checked(owner)["Speicher"]["state"] == "answers"
    # What the page held is read now: this run changes nothing without her yes, so another run takes the tile off.
    held = tool_dispatch.invoke(chat, "lumen_bookmarks_save", dict(tiles=[dict(id=read[0]["id"], trashed=True)]))
    assert held["done"] is False and len(page(owner)["tiles"]) == 2
    chat = native_worker.running_task(user)
    tool_dispatch.invoke(chat, "lumen_bookmarks_save", dict(tiles=[dict(id=read[0]["id"], trashed=True)]))
    service.asked.clear()
    trash = tool_dispatch.invoke(chat, "lumen_bookmarks_read", dict(trashed=True))["tiles"]
    assert [tile["name"] for tile in trash] == ["Speicher"] and service.asked == []
    # A refused tile saves none of the call.
    chat = native_worker.running_task(user)
    assert refused(chat, "lumen_bookmarks_save", dict(tiles=[dict(url="https://gut.example"), dict(url="file:///etc")])) is not None
    assert len(page(owner)["tiles"]) == 1
    _, stranger = account()
    assert tool_dispatch.invoke(native_worker.running_task(stranger), "lumen_bookmarks_read", {})["tiles"] == []


def test_a_run_nobody_watches_writes_sentences_and_changes_nothing_else(isolated_database):
    owner, user = account()
    tile, = saved(owner, dict(url="https://speicher.example", name="Speicher"))
    run = routine_task(owner, user)
    assert {"lumen_bookmarks_read", "lumen_bookmarks_save"} <= names(run)
    done = tool_dispatch.invoke(run, "lumen_bookmarks_save", dict(tiles=[dict(id=tile["id"], note="Letzte Sicherung heute 3 Uhr.")]))
    assert done["tiles"][0]["name"] == "Speicher"
    assert page(owner)["tiles"][0]["note"] == "Letzte Sicherung heute 3 Uhr."
    sentence = dict(id=tile["id"], note="Zweiter Satz.")
    for change in (dict(url="https://neu.example"), dict(id=tile["id"], name="Anders"), dict(id=tile["id"], url="https://neu.example"),
                   dict(id=tile["id"], group="Neu"), dict(id=tile["id"], position=3), dict(id=tile["id"], trashed=True),
                   dict(id=tile["id"], note="x", trashed=False), dict(id=tile["id"], system=""), dict(id=tile["id"])):
        status, text = refused(run, "lumen_bookmarks_save", dict(tiles=[sentence, change]))
        assert status == 403 and "nur Sätze" in text, (change, status, text)
    now, = page(owner)["tiles"]
    assert (now["note"], now["name"], now["url"], page(owner)["trash"]) == ("Letzte Sicherung heute 3 Uhr.", "Speicher", "https://speicher.example/", [])


def purge(client, tile=None, **kwargs):
    return client.delete(PAGE + "/trash" + (f"?id={tile['id']}" if tile else ""), **kwargs)


def test_only_what_is_in_the_trash_is_deleted_for_good_and_only_by_its_person(isolated_database):
    owner, user = account()
    other, _ = account()
    kept, one, two = saved(owner, *[dict(url=f"https://{name}.example") for name in ("bleibt", "eins", "zwei")])
    theirs, = saved(other, dict(url="https://fremd.example"))
    saved(other, dict(id=theirs["id"], trashed=True))
    saved(owner, dict(id=one["id"], trashed=True), dict(id=two["id"], trashed=True))
    # Not a tile on the page, not another account's, not without the session's proof; a wrong word is not „all“.
    assert purge(owner, kept).status_code == 404 and purge(owner, theirs).status_code == 404
    assert purge(owner, one, headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    assert owner.delete(PAGE + "/trash?ids=" + one["id"]).status_code == 400
    # Lumen's tool moves into the trash and back; it deletes nothing for good.
    assert refused(native_worker.running_task(user), "lumen_bookmarks_save", dict(tiles=[dict(id=one["id"], deleted=True)])) is not None
    assert len(page(owner)["trash"]) == 2
    assert purge(owner, one).json() == dict(removed=1) and purge(owner, one).status_code == 404
    assert [tile["id"] for tile in page(owner)["trash"]] == [two["id"]]
    assert purge(owner).json() == dict(removed=1) and purge(owner).json() == dict(removed=0)
    assert [tile["id"] for tile in page(owner)["tiles"]] == [kept["id"]] and page(owner)["trash"] == []
    assert [tile["id"] for tile in page(other)["trash"]] == [theirs["id"]]


def system(user):
    """A synthetic system of the person in Infrastruktur."""
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,'Speicherkammer','server')",
                   (identity, user["id"], Jsonb(dict(hostname="speicherkammer.example"))))
    return str(identity)


def test_a_tile_names_one_of_the_persons_own_systems(isolated_database):
    owner, user = account()
    _, stranger = account()
    nas, foreign = system(user), system(stranger)
    tile, = saved(owner, dict(url="https://speicher.example", system=nas))
    assert tile["system"] == nas and page(owner)["tiles"][0]["system"] == nas
    # Only an own system; another change leaves it; an empty one takes the tile off it.
    for wrong in (foreign, str(uuid4()), "kein-system"):
        assert "Infrastruktur" in saved(owner, dict(id=tile["id"], system=wrong), status=400)["detail"], wrong
    assert saved(owner, dict(id=tile["id"], name="Ablage"))[0]["system"] == nas
    assert saved(owner, dict(id=tile["id"], system=""))[0]["system"] is None
    chat = native_worker.running_task(user)
    assert tool_dispatch.invoke(chat, "lumen_bookmarks_save", dict(tiles=[dict(id=tile["id"], system=nas)]))["tiles"][0]["system"] == nas
    assert tool_dispatch.invoke(chat, "lumen_bookmarks_read", {})["tiles"][0]["system"] == nas
    chat = native_worker.running_task(user)
    assert refused(chat, "lumen_bookmarks_save", dict(tiles=[dict(id=tile["id"], system=foreign)])) is not None
    assert page(owner)["tiles"][0]["system"] == nas
    # Removing the system keeps the tile.
    with connection() as db:
        db.execute("DELETE FROM infrastructure_systems WHERE id=%s", (nas,))
    assert (page(owner)["tiles"][0]["system"], page(owner)["tiles"][0]["name"]) == (None, "Ablage")


def test_the_two_tools_are_placed_like_a_record_and_a_read_of_foreign_text():
    read, save = (tool_dispatch.TOOLS["lumen_bookmarks_" + name] for name in ("read", "save"))
    assert (read["writes"], read["reads_foreign"], read["reads_private"], read["private"], read["carries_out"]) == (False, True, True, True, False)
    assert (save["writes"], save["effect"], save["area"], save["private"], save["parent_only"]) == (True, "records", None, True, True)
    assert save["inputSchema"]["properties"]["tiles"]["maxItems"] == 50


def test_a_paired_program_reads_the_tiles_and_writes_none(isolated_database):
    import paired_mcp as mcp
    from fastapi import HTTPException
    from paired_mcp import token_user

    owner, user = account()
    saved(owner, dict(url="http://kein-name.invalid", name="Speicher"))
    device = owner.post("/api/devices", json={"name": "Read only bridge", "capabilities": ["tasks"]}).json()
    token = mcp.caller.set(token_user(device["token"]))
    try:
        assert [tile["name"] for tile in mcp.lumen_server_read("lumen_bookmarks_read")["result"]["tiles"]] == ["Speicher"]
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_bookmarks_save", dict(tiles=[dict(url="https://neu.example")]))
    finally:
        mcp.caller.reset(token)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM bookmarks").fetchone()["n"] == 1
