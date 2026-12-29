"""Exercise the updater binary with a disposable CA and a provider's network namespace.
Only the pinned local Caddy image runs. No published ports, VPN software or account."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import select
import socket
import ssl
import subprocess
import time
import uuid

import pytest

from test_rust_api import rust_server as rust_server
from test_server_remote import admin, call, remote as remote

IMAGE = os.getenv("LUMEN_CADDY_TEST_IMAGE")
ROOT = Path(__file__).resolve().parents[1]
NAME = "lumen.example.ts.net"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=20).strip()


@contextmanager
def guest(*args):
    container = docker("run", "-d", "--rm", "--pull=never", "--cap-drop=ALL",
                       "--security-opt=no-new-privileges", *args)
    try:
        yield container
    finally:
        subprocess.run(["docker","stop","-t","1",container], stdout=subprocess.DEVNULL, timeout=10)


def local_program(program):
    # The local test binary may use glibc. The release binary is static.
    deps = subprocess.run(["ldd",program], capture_output=True, text=True).stdout.splitlines()
    args = ["-v",f"{program}:/probe:ro"]
    loader = None
    for line in deps:
        path = line.split("=>")[-1].strip().split(" ")[0]
        if path.startswith("/"):
            name = Path(path).name
            args += ["-v",f"{path}:/lib-test/{name}:ro"]
            if name.startswith("ld-"):
                loader = "/lib-test/"+name
    if loader:
        return [*args,"--entrypoint",loader,IMAGE,"--library-path","/lib-test","/probe"]
    return [*args,"--entrypoint","/probe",IMAGE]


def read_until(stream, end):
    data = b""
    while end not in data:
        assert select.select([stream], [], [], 6)[0], "No streaming response"
        chunk = os.read(stream.fileno(), 8192)
        assert chunk, "Connection closed prematurely"
        data += chunk
    return data


@pytest.mark.skipif(not IMAGE, reason="needs the pinned Caddy image")
@pytest.mark.parametrize("mode", ["tls","pass"])
def test_private_web_port_preserves_tls_host_websocket_and_stream(tmp_path, mode, remote):
    server, service, row = remote
    owner, _ = admin()
    provider = "netbird" if mode == "pass" else "tailscale"
    row.update(id=provider, state="starting")
    enabled = call(server, owner, "enable", provider=provider, revision=0, key="synthetic")
    assert enabled.status_code == 200 and service.seen[-1]["request"]["op"] == "enable"
    assert not row["registration"]
    subprocess.run(["cargo","build","--locked","--manifest-path", ROOT/"updater/Cargo.toml"],check=True)
    program = Path(os.environ.get("CARGO_TARGET_DIR",ROOT/"updater/target"))/"debug/lumen-updater"
    web = tmp_path/"web"
    web.mkdir()
    (web/"Caddyfile").write_text("""{
 admin off
 auto_https disable_redirects
}
https://lumen.example.ts.net:9443 {
 tls internal
 reverse_proxy unix//fixture/api.sock {
  header_up X-Seen-SNI {http.request.tls.server_name}
 }
}
""")
    with ExitStack() as stack:
        api = stack.enter_context(socket.socket(socket.AF_UNIX))
        api.bind(str(web/"api.sock"))
        api.listen()
        api.settimeout(6)
        net = "lumen-test-"+uuid.uuid4().hex
        docker("network","create","--internal",net)
        stack.callback(docker,"network","rm",net)
        uid = f"{os.getuid()}:{os.getgid()}"
        stack.enter_context(guest("--network",net,"--network-alias","lumen-web","--user",uid,
            "-v",f"{web}:/fixture","-e","XDG_DATA_HOME=/fixture","-e","XDG_CONFIG_HOME=/fixture",
            "--entrypoint","caddy",IMAGE,"run","--config","/fixture/Caddyfile"))
        root = web/"caddy/pki/authorities/local/root.crt"
        until=time.monotonic()+8
        while not root.exists():
            assert time.monotonic()<until, "Local CA did not start"
            time.sleep(.05)
        peer = stack.enter_context(guest("--network",net,"--user",uid,"--entrypoint","sleep",IMAGE,"120"))
        forward = stack.enter_context(guest("--network","container:"+peer,"--user",uid,
            "-v",f"{root}:/root.crt:ro",*local_program(program),
            "forward-web",mode,"lumen-web:9443",NAME,"8443"))
        time.sleep(.3)
        assert docker("inspect","--format","{{.State.Running}}",forward)=="true"
        # The control double now reports the device. The actual admin API registers it.
        address = "https://" + NAME + (":8443" if mode == "pass" else "")
        row.update(state="online", address=address, revision=1)
        assert call(server, owner).json()["providers"][0]["address"] == address
        assert server.get("/api/internal/server-addresses/certificate", params={"domain": NAME}).status_code == 204
        # No other listener in the substitute, including on its non-loopback addresses.
        for table in ("tcp","tcp6","udp","udp6"):
            rows = docker("exec",peer,"cat","/proc/net/"+table).splitlines()[1:]
            opened = [r.split()[1] for r in rows if r.split()[3] in ("0A","07") and not r.split()[1].startswith("0B00007F:")]
            assert opened == (["0100007F:20FB"] if table=="tcp" else [])
        def bridge_to_server():
            # Only this socket connects the internal Docker bridge to the disposable Rust API.
            with api.accept()[0] as request, socket.create_connection(
                    ("127.0.0.1", server.base_url.port), timeout=6) as target:
                head = read_until(request,b"\r\n\r\n")
                assert b"host: " + address[8:].encode() + b"\r\n" in head.lower()
                assert b"x-seen-sni: " + NAME.encode() + b"\r\n" in head.lower()
                target.sendall(head[:-2] + b"Connection: close\r\n\r\n")
                while block := target.recv(8192):
                    request.sendall(block)

        query = b"GET /api/status HTTP/1.1\r\nHost: " + address[8:].encode() + b"\r\nConnection: close\r\n\r\n"
        if mode == "pass":
            # The phone, rather than the relay, sees and verifies the web certificate.
            caller, child = socket.socketpair()
            caller.settimeout(6)
            with caller, child, subprocess.Popen(["docker","exec","-i",peer,"nc","127.0.0.1","8443"],
                              stdin=child,stdout=child) as client:
                child.close()
                with ssl.create_default_context(cafile=root).wrap_socket(caller,server_hostname=NAME) as phone:
                    phone.sendall(query)
                    bridge_to_server()
                    assert b"200 OK" in phone.recv(1024)
            return
        with subprocess.Popen(["docker","exec","-i",peer,"nc","127.0.0.1","8443"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as client:
            client.stdin.write(query)
            bridge_to_server()
            assert b"200 OK" in read_until(client.stdout,b"\r\n\r\n")
        for upgrade in (False, True):
            with subprocess.Popen(["docker","exec","-i",peer,"nc","127.0.0.1","8443"],
                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as client:
                extra=b"Connection: Upgrade\r\nUpgrade: websocket\r\n" if upgrade else b""
                client.stdin.write(b"GET /api/probe HTTP/1.1\r\nHost: "+NAME.encode()+b"\r\nOrigin: https://"+NAME.encode()+b"\r\nX-Forwarded-For: 192.0.2.45\r\n"+extra+b"\r\n")
                with api.accept()[0] as request:
                    head = read_until(request,b"\r\n\r\n").lower()
                    assert b"192.0.2.45" not in head
                    for field in ["x-seen-sni: "+NAME,"host: "+NAME,"origin: https://"+NAME]:
                        assert field.encode()+b"\r\n" in head
                    if upgrade:
                        request.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
                        assert b"101" in read_until(client.stdout,b"\r\n\r\n")
                        client.stdin.write(b"\x81\x82abcd\x09\x0b")
                        read_until(request,b"\x81\x82abcd\x09\x0b")
                        request.sendall(b"\x81\x02hi")
                        read_until(client.stdout,b"\x81\x02hi")
                    else:
                        request.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: first\n\n")
                        read_until(client.stdout,b"data: first\n\n")
                        request.sendall(b"data: second\n\n")
                        read_until(client.stdout,b"data: second\n\n")
