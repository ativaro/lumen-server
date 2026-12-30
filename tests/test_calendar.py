from datetime import date, datetime, timezone
import pytest
from icalendar import Calendar
from rust_tool_fixture import drive_tools as drive_tools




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
            if data.get("blocked_discovery"):
                data["ready"].set()
                if not data["release"].wait(5):
                    return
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
            if data.get("blind"):
                return self.respond(b"", 503)
            items = {} if data.get("late") else data.get("kept", {"/cal/item.ics": data["ics"]})
            self.respond(
                (
                    '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                    + "".join(
                        f'<d:response><d:href>{path}</d:href><d:propstat><d:prop><d:getetag>"one"</d:getetag><c:calendar-data>{escape(ics)}'
                        "</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
                        for path, ics in items.items()
                    )
                    + "</d:multistatus>"
                ).encode()
            )

        def keep(self, document):
            """A calendar that holds what is written (`data["kept"]`). One write can go wrong (`data["fault"]`):
            "lost" never arrives; "swallowed" and "broke" are carried out, then no answer or a server error. With
            `data["taken"]` it remembers every name it held and refuses each with that code, with `data["refuse"]`
            every write; with `data["late"]` it shows nothing yet."""
            if data.get("refuse"):
                return self.respond(b"", data["refuse"])
            fault, status = data.pop("fault", None), 201
            named = data.setdefault("named", set())
            if fault != "lost":
                if self.headers.get("If-None-Match") == "*" and self.path in (named if "taken" in data else data["kept"]):
                    status = data.get("taken", 412)
                else:
                    data["kept"][self.path] = document.decode()
                    named.add(self.path)
            if fault in ("lost", "swallowed"):
                self.close_connection = True
                self.connection.close()
                return
            self.respond(b"", 500 if fault == "broke" else status)

        def do_PUT(self):
            document = self.rfile.read(int(self.headers["Content-Length"]))
            writes.append((self.headers.get("If-Match"), document))
            data.setdefault("write_conditions", []).append(
                {"match": self.headers.get("If-Match"), "create": self.headers.get("If-None-Match")}
            )
            if "kept" in data:
                return self.keep(document)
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
    target = {"host": host, "port": httpd.server_port}
    monkeypatch.setenv("SSL_CERT_FILE", str(certfile))
    try:
        yield {"target": target, "cfg": cfg, "writes": writes, "data": data}
    finally:
        data["release"].set()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)




pytestmark = pytest.mark.usefixtures("isolated_database")


