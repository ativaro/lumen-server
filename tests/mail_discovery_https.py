"""Run with python3 tests/mail_discovery_https.py <Cargo lib test binary> on Linux.
Only the loopback interface exists here. Give the real resolver a private hosts file
and map the one approved HTTPS address to the local listener in the test build.
"""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading


def isolated(binary):
    with tempfile.TemporaryDirectory() as tmp:
        hosts = Path(tmp) / "hosts"
        hosts.write_text("""127.0.0.1 localhost autoconfig.private.example
10.0.0.1 autoconfig.mixed.example
1.1.1.1 autoconfig.mixed.example autoconfig.good.example autoconfig.large.example
1.1.1.1 autoconfig.stream.example autoconfig.redirect.example autoconfig.wrong.example
1.1.1.2 in.good.example out.good.example
""")
        nss = Path(tmp) / "nsswitch.conf"
        nss.write_text("hosts: files\n")
        subprocess.run(["bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent",
                        "--ro-bind", "/", "/", "--ro-bind", str(hosts), "/etc/hosts",
                        "--ro-bind", str(nss), "/etc/nsswitch.conf", "--proc", "/proc", "--dev", "/dev",
                        "--tmpfs", "/tmp", "--chdir", "/tmp", "--setenv", "HOME", "/tmp",
                        sys.executable, str(Path(__file__).resolve()), "--inside", str(Path(binary).resolve())],
                       check=True, timeout=35)


def listener(binary):
    def openssl(*args):
        subprocess.run(["openssl", *args], check=True, capture_output=True)

    pair = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    openssl("req", "-x509", *pair, "-keyout", "ca.key", "-out", "ca.pem", "-days", "1", "-subj", "/CN=fixture")
    openssl("req", *pair, "-keyout", "site.key", "-out", "site.csr", "-subj", "/CN=fixture")
    names = ["good", "redirect", "large", "stream"]
    san = ",".join("DNS:autoconfig." + name + ".example" for name in names)
    Path("site.ext").write_text("subjectAltName=" + san + "\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
    openssl("x509", "-req", "-in", "site.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
            "-days", "1", "-extfile", "site.ext", "-out", "site.pem")
    calls, closed, handshakes = [], [], []

    class Config(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            host = self.headers["Host"]
            calls.append((host, self.path))
            assert "Authorization" not in self.headers and "Cookie" not in self.headers
            name = host.split(".")[1]
            self.send_response(302 if name == "redirect" else 200)
            self.send_header("Connection", "close")
            if name == "good":
                xml = b"""<clientConfig><emailProvider><domain>good.example</domain>
                <incomingServer type="imap"><hostname>in.good.example</hostname><port>993</port><socketType>SSL</socketType></incomingServer>
                <outgoingServer type="smtp"><hostname>out.good.example</hostname><port>465</port><socketType>SSL</socketType></outgoingServer>
                </emailProvider></clientConfig>"""
                self.send_header("Content-Length", "65536")
                self.end_headers()
                self.wfile.write(xml.ljust(65536))
                return
            if name == "redirect":
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            if name == "large":
                self.send_header("Content-Length", "65537")
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if name == "stream":
                for _ in range(16):
                    self.wfile.write(b"1000\r\n" + b"x" * 4096 + b"\r\n")
                self.wfile.write(b"1\r\nx\r\n")
            # Never complete either response. The client must stop before its three-second deadline.
            self.connection.settimeout(2)
            if self.connection.recv(1) == b"":
                closed.append(name)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain("site.pem", "site.key")
    ctx.set_servername_callback(lambda _, name, __: handshakes.append(name))
    with ThreadingHTTPServer(("127.0.0.1", 0), Config) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(os.environ, SSL_CERT_FILE="/tmp/ca.pem", LUMEN_TEST_DNS="127.0.0.1:1",
                   LUMEN_TEST_HTTPS_PORT=str(server.server_port))
        result = subprocess.run([binary, "--ignored", "--exact", "web_tools::tests::autoconfig_https"],
                                env=env, stdout=subprocess.PIPE, text=True, timeout=25)
        print(result.stdout)
        assert result.returncode == 0 and "1 passed" in result.stdout
        server.shutdown()
    assert handshakes == ["autoconfig." + name + ".example" for name in names + ["wrong"]], handshakes
    assert calls == [("autoconfig." + name + ".example", "/mail/config-v1.1.xml") for name in names], calls
    assert sorted(closed) == ["large", "stream"], closed


if __name__ == "__main__":
    if sys.argv[1] == "--inside":
        listener(sys.argv[2])
    else:
        isolated(sys.argv[1])
