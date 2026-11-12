from datetime import date, datetime, timezone
import pytest
from icalendar import Calendar
from server import calendar_dav as dav
from rust_tool_fixture import drive_tools as drive_tools


def test_calendar_path_xml_and_original_preservation(monkeypatch):
    target = {"host": "calendar.test", "port": 443}
    for path in (
        "",
        "https://evil.test/cal",
        "/cal/%2e%2e/secret",
        "/cal/%0d%0aHeader",
        "/cal/\\file",
        "/cal/?query=x",
    ):
        with pytest.raises(ValueError):
            dav.safe_path(path, target)
    assert dav.safe_path("/cal/Größe.ics", target) == "/cal/Gr%C3%B6%C3%9Fe.ics"
    monkeypatch.setattr(dav, "request", lambda *args: (207, {}, b'<!DOCTYPE x [<!ENTITY foo "bar">]><x/>'))
    with pytest.raises(Exception):
        dav.properties(target, {}, "/dav", "")
    monkeypatch.setattr(dav, "collections", lambda *args: [{"path": "/cal/", "name": "Personal"}])
    raw = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:fixture\r\nDTSTART:20261006T100000Z\r\nDTEND:20261006T110000Z\r\nSUMMARY:Before\r\nX-EXAMPLE:keep\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT10M\r\nDESCRIPTION:Reminder\r\nEND:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    monkeypatch.setattr(dav, "request", lambda *args: (200, {"etag": '"one"'}, raw))
    values = dict(
        calendar="/cal/",
        path="/cal/a.ics",
        etag='"one"',
        start=datetime(2026, 10, 6, 12, tzinfo=timezone.utc),
        end=datetime(2026, 10, 6, 13, tzinfo=timezone.utc),
        title="After",
        description="",
        location="",
    )
    result = dav.prepare(target, {}, values)
    event = Calendar.from_ical(result["ics"]).walk("VEVENT")[0]
    assert str(event["uid"]) == "fixture" and str(event["x-example"]) == "keep"
    assert len(event.walk("VALARM")) == 1 and result["before"]["title"] == "Before"
    with pytest.raises(Exception) as failure:
        dav.prepare(target, {}, {**values, "etag": '"old"'})
    assert failure.value.status_code == 409
    raw = raw.replace(b"UID:fixture", b"UID:fixture\r\nRRULE:FREQ=DAILY")
    with pytest.raises(Exception) as failure:
        dav.prepare(target, {}, values)
    assert failure.value.status_code == 409


@pytest.fixture
def dav_server(monkeypatch, tmp_path):
    import ssl
    import socket
    import ipaddress
    import threading
    import base64
    from datetime import timedelta
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from server import service_access

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        host = probe.getsockname()[0]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    certfile, keyfile = tmp_path / "cert.pem", tmp_path / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    cfg = {"username": "fixture", "password": "synthetic-dav-key", "path": "/dav"}
    writes = []
    ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:fixture\r\nDTSTART:20261006T100000Z\r\nDTEND:20261006T110000Z\r\nRECURRENCE-ID:20261006T100000Z\r\nSUMMARY:Expanded occurrence\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"

    data = {"ics": ics, "requests": [], "ready": threading.Event(), "release": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            data["requests"].append(("GET", self.path, b""))
            handler = data.get("get_handler")
            if handler is None:
                self.send_error(404)
                return
            status, headers, body = handler(self.path, self.headers)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def provider_write(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data["requests"].append((self.command, self.path, body))
            handler = data.get("request_handler")
            if handler is None:
                self.send_error(404)
                return
            status, headers, result = handler(self.command, self.path, self.headers, body)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

        do_POST = provider_write
        do_PATCH = provider_write

        def respond(self, body, status=207):
            assert (
                self.headers["Authorization"]
                == "Basic " + base64.b64encode(b"fixture:synthetic-dav-key").decode()
            )
            body = data.get("response_override", body)
            status = data.get("status", status)
            self.send_response(status)
            if "location" in data:
                self.send_header("Location", data["location"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_PROPFIND(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            data["requests"].append(("PROPFIND", self.path, body))
            props = {
                "/dav": (
                    "<d:current-user-principal><d:href>/principal</d:href></d:current-user-principal>",
                    "/dav",
                ),
                "/principal": (
                    "<c:calendar-home-set><d:href>/home/</d:href></c:calendar-home-set>",
                    "/principal",
                ),
                "/home/": (
                    "<d:resourcetype><c:calendar/></d:resourcetype><d:displayname>Personal</d:displayname>",
                    "/cal/",
                ),
            }[self.path]
            self.respond(
                (
                    '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>'
                    + props[1]
                    + "</d:href><d:propstat><d:prop>"
                    + props[0]
                    + "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>"
                ).encode()
            )

        def do_REPORT(self):
            from xml.sax.saxutils import escape

            body = self.rfile.read(int(self.headers["Content-Length"]))
            data["requests"].append(("REPORT", self.path, body))
            if data.get("blocked"):
                data["ready"].set()
                if not data["release"].wait(5):
                    return
            assert b'<c:expand start="' in body
            self.respond(
                (
                    '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>/cal/item.ics</d:href><d:propstat><d:prop><d:getetag>"one"</d:getetag><c:calendar-data>'
                    + escape(data["ics"])
                    + "</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response></d:multistatus>"
                ).encode()
            )

        def do_PUT(self):
            writes.append(
                (self.headers.get("If-Match"), self.rfile.read(int(self.headers["Content-Length"])))
            )
            data.setdefault("write_conditions", []).append(
                {"match": self.headers.get("If-Match"), "create": self.headers.get("If-None-Match")}
            )
            if data.get("drop_put_response"):
                self.close_connection = True
                self.connection.close()
                return
            self.respond(
                b"",
                data.get(
                    "put_status",
                    204
                    if self.headers.get("If-Match") == '"one"' or self.headers.get("If-None-Match") == "*"
                    else 412,
                ),
            )

    httpd = ThreadingHTTPServer((host, 0), Handler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certfile, keyfile)
    httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    verified = ssl.create_default_context(cafile=str(certfile))
    monkeypatch.setattr(service_access, "resolve", lambda _: host)
    monkeypatch.setattr(service_access.ssl, "create_default_context", lambda *args, **kwargs: verified)
    target = {"host": host, "port": httpd.server_port}
    monkeypatch.setenv("SSL_CERT_FILE", str(certfile))
    try:
        yield {"target": target, "cfg": cfg, "writes": writes, "data": data}
    finally:
        data["release"].set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_real_tls_discovery_expansion_and_etag(dav_server):
    target, cfg, writes, data = (dav_server[k] for k in ("target", "cfg", "writes", "data"))
    ics = data["ics"]
    assert dav.collections(target, cfg) == [{"path": "/cal/", "name": "Personal", "writable": None}]
    result = dav.events(target, cfg, "/cal/", date(2026, 10, 1), date(2026, 11, 1))
    assert result[0]["recurring"] and result[0]["title"] == "Expanded occurrence"
    assert dav.request(target, cfg, "PUT", "/cal/item.ics", ics.encode(), {"If-Match": '"one"'})[0] == 204
    assert dav.request(target, cfg, "PUT", "/cal/item.ics", ics.encode(), {"If-Match": '"old"'})[0] == 412
    with pytest.raises(Exception):
        dav.request({**target, "host": "wrong.test"}, cfg, "PROPFIND", "/dav", b"")
    assert len(writes) == 2


pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.mark.parametrize(
    "start_line", ["DTSTART:20261102T100000", "DTSTART;TZID=Europe/Zurich:20261102T100000"]
)
def test_title_edit_preserves_original_dav_time_properties(monkeypatch, start_line):
    from datetime import datetime
    from icalendar import Calendar

    raw = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:preserved\r\n"
        + start_line
        + "\r\nDURATION:PT1H\r\nSUMMARY:Original\r\nX-VENDOR-COLOR:keep\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()
    monkeypatch.setattr(dav, "selected", lambda *args: "/cal/")
    monkeypatch.setattr(dav, "safe_path", lambda path, target: path)
    monkeypatch.setattr(dav, "request", lambda *args: (200, {"etag": '"original"'}, raw))
    result = dav.prepare(
        {},
        {},
        dict(
            calendar="/cal/",
            path="/cal/event.ics",
            etag='"original"',
            start=datetime.fromisoformat("2026-11-02T10:00:00+01:00"),
            end=datetime.fromisoformat("2026-11-02T11:00:00+01:00"),
            title="Only title changes",
            description="",
            location="",
        ),
    )
    before = Calendar.from_ical(raw).walk("VEVENT")[0]
    after = Calendar.from_ical(result["ics"]).walk("VEVENT")[0]
    assert after["DTSTART"].to_ical() == before["DTSTART"].to_ical()
    assert after["DTSTART"].params == before["DTSTART"].params
    assert after["DURATION"].to_ical() == before["DURATION"].to_ical() and "DTEND" not in after
    assert str(after["X-VENDOR-COLOR"]) == "keep" and str(after["UID"]) == "preserved"
