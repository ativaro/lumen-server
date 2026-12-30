"""Exercise the real launcher with a synthetic Docker boundary and private data."""

from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
OLD = "registry.invalid/lumen/server-updater@sha256:" + "a" * 64
NEW = "registry.invalid/lumen/server-updater@sha256:" + "b" * 64


def native_binary():
    """The debug build of the native owner (its test seam keeps owners unchanged)."""
    return os.environ.get("LUMEN_RUST_TOOL_BINARY") or str(
        Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "rust/target")) / "debug/lumen-backend")
TOOL = r"""#!/usr/bin/python3
import json, os, pathlib, sys
root=pathlib.Path(ROOT)
fixture=pathlib.Path(FIXTURE)
args=sys.argv[1:]
with (fixture/'calls.jsonl').open('a') as log:
    log.write(json.dumps(args)+'\n')
broken=fixture/'broken-downloads'  # that many downloads in a row break off
if 'pull' in args and broken.exists() and (left:=int(broken.read_text())):
    broken.write_text(str(left-1)); print('EOF',file=sys.stderr); sys.exit(18)
if args[:2]==['image','inspect'] and (fixture/'not-loaded').exists():
    sys.exit(1)
if args[:2]==['compose','version']:
    print('Docker Compose version v2.39.0')
elif args[:2]==['context','inspect']:
    print('unix:///var/run/docker.sock')
elif args[:1]==['info']:
    fmt=args[args.index('--format')+1] if '--format' in args else ''
    cores=(fixture/'cores').read_text() if (fixture/'cores').exists() else '8'
    kernel=(fixture/'kernel').read_text() if (fixture/'kernel').exists() else '7.0.0-1-test'
    memory=(fixture/'memory').read_text() if (fixture/'memory').exists() else str(8<<30)
    print('amd64' if 'Architecture' in fmt else '/tmp' if 'DockerRootDir' in fmt else cores if 'NCPU' in fmt else kernel if 'KernelVersion' in fmt else memory if 'MemTotal' in fmt else '[]')
elif args[:2]==['buildx','version']:
    if (fixture/'no-buildx').exists():
        sys.exit(1)
elif args[:1]==['build']:
    if (fixture/'fail-build').exists():
        sys.exit(19)
elif args[:2]==['image','inspect']:
    image=args[-1]
    if 'updater' in image and (fixture/'updater-identity').exists():
        print('sha256:'+(fixture/'updater-identity').read_text()); sys.exit()
    char='1' if 'api' in image else '2' if 'web' in image else '3' if 'code' in image else '4'
    print('sha256:'+char*64)
elif args[:2]==['network','ls']:
    print('fixture-network')
elif args[:2]==['network','inspect']:
    print('172.17.0.0/16')
elif args[:1]==['inspect'] and args[-1]=='lumen-server-updater':
    if not (fixture/'updater-container').exists(): sys.exit(1)
    status,image=(fixture/'updater-container').read_text().split()
    fmt=args[args.index('--format')+1]
    print(fmt.replace('{{.State.Running}}',str(status in ('running','restarting')).lower())
          .replace('{{.State.Status}}',status).replace('{{.Config.Image}}',image))
elif args[:1]==['run'] and '--entrypoint' in args and args[args.index('--entrypoint')+1]=='sh':
    # A look into the data folder, done for real on the mounted folder.
    import subprocess
    folder=next(a for a in args if a.startswith('type=bind,src=')).split('src=',1)[1].split(',dst=',1)[0]
    sys.exit(subprocess.run(['sh','-c',args[-1].replace('/data/',folder+'/')]).returncode)
elif args[:1]==['run']:
    if args[-2:-1]==['name']:
        if (fixture/'no-updater-image').exists(): sys.exit(125)
        print('lumen-server')
    if 'container-install' in args:
        command=args[args.index('container-install')+1:]
        if command[0] not in ('preflight','probe'):
            import subprocess
            mount=next(a for a in args if a.startswith('type=bind,src='))
            directory=mount.split('src=',1)[1].split(',dst=',1)[0]
            # The native installer itself; owners stay unchanged in this unprivileged test. As in a container, it sees
            # only the variables that were passed with --env.
            env={'LUMEN_TEST_INSTALL_OWNERS':'keep', **dict(a.split('=',1) for i,a in enumerate(args) if args[i-1]=='--env')}
            sys.exit(subprocess.run([BINARY,'container-install',*command,'--directory',directory],env=env).returncode)
elif 'compose' in args:
    (fixture/'limit').write_text(os.environ.get('LUMEN_WORKER_DEFAULT',''))
    if 'ps' in args and 'web' in args: print('fixture-web')
    if 'readlink' in args:
        # The network each service sees; a service that is not listed is not running.
        networks=json.loads((fixture/'networks').read_text()) if (fixture/'networks').exists() else {}
        if args[-3] not in networks: sys.exit(1)
        print(networks[args[-3]])
    if 'up' in args and (fixture/'fail-start').exists():sys.exit(23)
    if 'up' in args and '--project-directory' in args:
        # Like PostgreSQL, which fills its folder on the first start.
        (pathlib.Path(args[args.index('--project-directory')+1])/'db/18').mkdir(parents=True,exist_ok=True)
"""


class SourceInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lumen-source-install-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text(TOOL.replace("ROOT", repr(str(ROOT))).replace("FIXTURE", repr(str(self.root)))
                          .replace("BINARY", repr(native_binary())))
        docker.chmod(0o755)
        # Only the launcher's processor question is answered here; every other search is the real grep.
        grep = self.bin / "grep"
        grep.write_text('#!/bin/sh\n[ "$*" = "-qw sse4_2 /proc/cpuinfo" ] && { [ ! -e '
                        + str(self.root / "no-sse42") + ' ]; exit; }\n[ "$*" = "-qw avx2 /proc/cpuinfo" ] && exit 0\n'
                        'exec /usr/bin/grep "$@"\n')
        grep.chmod(0o755)
        self.data = self.root / "instance"
        # The messages follow the system language; the assertions below read the German ones.
        self.env = dict(os.environ, PATH=str(self.bin) + ":/usr/bin:/bin", HOME=str(self.root), LC_ALL="de_DE.UTF-8")

    def run_installer(self, *args, entry="lumen", directory=True, open_browser=False):
        command = ["sh", str(ROOT / entry), *args]
        if directory:
            command += ["--directory", str(self.data)]
        if not open_browser:
            command += ["--no-open"]
        return subprocess.run(command, env=self.env, capture_output=True, text=True, timeout=20)

    def calls(self):
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_self_build_starts_without_private_registry_and_retains_keys(self):
        first = self.run_installer("install", "--build")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(len([c for c in self.calls() if c[0] == "build"]), 5)
        self.assertTrue(all(':building-' in c[c.index('-t')+1]
                            for c in self.calls() if c[0]=='build'))
        self.assertFalse(any(c[:1] in (["login"], ["pull"]) for c in self.calls()))  # no registry is asked for anything
        settings = (self.data / ".env").read_bytes()
        self.assertIn(b"http://localhost:18080", settings)
        self.assertIn(b'LUMEN_COOKIE_SECURE="false"', settings)
        images = (self.data / "images.env").read_text()
        self.assertIn("LUMEN_API_IMAGE=lumen-server-api:build-" + "1" * 64, images)
        self.assertIn("LUMEN_REST_IMAGE=lumen-rest-server:build-" + "4" * 64, images)
        self.assertEqual(len([c for c in self.calls() if c[0] == "tag"]), 4)
        # Every call of the helper program (check of the machine, preparation, answer of the web page) names the language.
        helpers = [c for c in self.calls() if c[0] == "run" and ("container-install" in c or c[-1] == "preflight")]
        self.assertGreaterEqual(len(helpers), 4)
        self.assertTrue(all("LUMEN_LANG=de" in c for c in helpers), helpers)
        (self.data / "app" / "keep").write_text("private content")
        second = self.run_installer("start")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual((self.data / ".env").read_bytes(), settings)
        self.assertEqual((self.data / "app" / "keep").read_text(), "private content")
        self.assertEqual(len([c for c in self.calls() if c[0] == "build"]), 5)

    def test_the_helper_program_refuses_in_the_language_of_the_launcher(self):
        # The refusal comes from the native program in its container; the launcher tells it which language to use.
        german = ("de_DE.UTF-8", "Lumen: Die E-Mail-Adresse ist ungültig", "email address")
        english = ("C", "Lumen: The email address is invalid", "E-Mail")
        for locale, said, other in (german, english):
            (self.root / "calls.jsonl").unlink(missing_ok=True)
            self.env["LC_ALL"] = locale
            result = self.run_installer("install", "--build", "--email", "no-address")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(said, result.stderr)
            self.assertNotIn(other, result.stderr)
            self.assertFalse((self.data / ".lumen-install.json").exists())

    def test_build_without_buildx_stops_before_any_build_and_names_the_package(self):
        (self.root / "no-buildx").touch()
        result = self.run_installer("install", "--build")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sudo apt install docker-buildx", result.stderr)
        self.assertFalse(any(c[0] == "build" for c in self.calls()))
        self.assertFalse((self.data / ".lumen-install.json").exists())

    def assert_stopped_before_anything(self, result, *words):
        self.assertNotEqual(result.returncode, 0)
        for word in words:
            self.assertIn(word, result.stderr)
        self.assertFalse(any(c[0] in ("build", "pull", "run", "compose") and c[1:2] != ["version"]
                             for c in self.calls()))
        self.assertFalse(self.data.exists())

    def test_one_core_can_install_and_start(self):
        (self.root / "cores").write_text("1")
        for args in [("install", "--build"), ("start",)]:
            result = self.run_installer(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any("{{.NCPU}}" in c for c in self.calls()))

    def test_install_and_start_pass_the_same_memory_default_outside_the_operators_file(self):
        for args in [("install", "--build"), ("start",), ("start",)]:
            result = self.run_installer(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            limit = (self.root / "limit").read_text()
            self.assertRegex(limit, r"^[1-9][0-9]*g$")
            settings = self.data / ".env"
            if args[0] == "install":
                initial = limit
                self.assertNotIn("LUMEN_WORKER", settings.read_text())
                own = settings.read_bytes() + b"LUMEN_WORKER_MEMORY=7g\n"
                settings.write_bytes(own)
            else:
                self.assertEqual(limit, initial)
                self.assertEqual(settings.read_bytes(), own)

    def test_the_memory_default_follows_what_docker_reports(self):
        # Inside an LXC a container's /proc/meminfo shows the whole host; only Docker sees the machine.
        for args, gib, limit in [(("install", "--build"), 200, "100g"), (("start",), 8, "4g")]:
            (self.root / "memory").write_text(str(gib << 30))
            result = self.run_installer(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((self.root / "limit").read_text(), limit)

    def test_processor_without_sse42_stops_before_the_long_build(self):
        (self.root / "no-sse42").touch()
        self.assert_stopped_before_anything(
            self.run_installer("install", "--build"), "fehlt SSE4.2", "„host“")

    def test_kernel_older_than_6_12_stops_before_anything(self):
        for release in ("6.8.0-147-generic", "6.11.9", "5.15.0-1-generic"):
            (self.root / "kernel").write_text(release)
            self.assert_stopped_before_anything(
                self.run_installer("install", "--build"), f"({release}) ist zu alt", "ab Linux 6.12")

    def test_kernel_6_12_is_enough(self):
        (self.root / "kernel").write_text("6.12.0")
        result = self.run_installer("install", "--build")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ip_web_address_is_named_to_the_web_server(self):
        result = self.run_installer("install", "--build", "--origin", "https://192.0.2.10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.data / "caddy-config/lumen-global.caddy").read_text(), "default_sni 192.0.2.10\n")
        self.assertIn("„Dieses Gerät einrichten“", result.stdout)
        self.assertNotIn("lumen certificate", result.stdout)

    def test_the_web_server_serves_the_random_windows_below_the_preview_address(self):
        caddy = self.bin / "caddy"
        caddy.write_text('#!/bin/sh\necho "$LUMEN_WEB_ADDRESS|${LUMEN_PREVIEW_HOST:-}"\n')
        caddy.chmod(0o755)

        def served(**settings):
            env = dict(PATH=self.env["PATH"], LUMEN_ORIGIN="https://lumen.test:8443",
                       LUMEN_API_UPSTREAM="127.0.0.1:1", **settings)
            return subprocess.run(["sh", str(ROOT / "deploy/web-entrypoint.sh")], env=env, capture_output=True,
                                  text=True, check=True, timeout=10).stdout.strip()

        self.assertEqual(served(), "https://lumen.test:8443|")
        self.assertEqual(served(LUMEN_CODE_PREVIEW_ORIGIN=""), "https://lumen.test:8443|")
        self.assertEqual(served(LUMEN_CODE_PREVIEW_ORIGIN="https://preview.lumen.test:8443"),
                         "https://lumen.test:8443, https://*.preview.lumen.test:8443|*.preview.lumen.test")
        # A gateway with an address of its own (behind another proxy, or in Kubernetes) keeps exactly that one.
        self.assertEqual(served(LUMEN_CODE_PREVIEW_ORIGIN="https://preview.lumen.test", LUMEN_WEB_ADDRESS="https://:8443"),
                         "https://:8443|*.preview.lumen.test")

    @unittest.skipUnless(os.environ.get("LUMEN_CADDY_TEST_IMAGE"), "Explicit pinned gateway image required")
    def test_ip_web_address_answers_through_docker_port_forwarding(self):
        # Like a browser: no server name is sent for an IP, and Caddy's own address is another one.
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        result = self.run_installer("install", "--build", "--origin", origin)
        self.assertEqual(result.returncode, 0, result.stderr)
        name = "lumen-ip-test-" + str(port)

        def docker(*args, **options):
            return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30, **options)

        self.addCleanup(docker, "rm", "-f", name)
        docker("run", "-d", "--pull=never", "--name", name, "-p", f"127.0.0.1:{port}:{port}",
               "-v", f"{ROOT}/deploy/Caddyfile:/etc/caddy/Caddyfile:ro",
               "-v", f"{ROOT}/deploy/web-entrypoint.sh:/opt/lumen-web:ro",
               "-v", f"{self.data}/caddy-config:/config:ro",
               "-e", "LUMEN_ORIGIN=" + origin, "-e", "LUMEN_TLS=internal", "-e", "LUMEN_API_UPSTREAM=127.0.0.1:1", "--entrypoint", "sh",
               os.environ["LUMEN_CADDY_TEST_IMAGE"],
               "/opt/lumen-web", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile", check=True)
        end = time.monotonic() + 15
        while True:
            ca = docker("exec", name, "cat", "/data/caddy/pki/authorities/local/root.crt")
            try:
                connection = HTTPSConnection("127.0.0.1", port, timeout=3,
                                             context=ssl.create_default_context(cadata=ca.stdout or None))
                connection.request("GET", "/")
                self.assertLess(connection.getresponse().status, 500)
                break
            except OSError as error:
                self.assertLess(time.monotonic(), end, str(error) + docker("logs", name).stderr[-2000:])
                time.sleep(0.2)

        def get(path):
            connection = HTTPSConnection("127.0.0.1", port, timeout=3, context=ssl.create_default_context(cadata=ca.stdout))
            with contextlib.closing(connection):
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, response.getheader("content-type"), response.read().decode(errors="replace")

        # The devices fetch the public root, and this one file only: the private key lies next to it.
        self.assertEqual(get("/lumen-server-ca.crt"), (200, "application/x-x509-ca-cert", ca.stdout))
        for path in ("/root.key", "/lumen-server-ca.crt/../root.key", "/lumen-server-ca.crt/%2e%2e/root.key",
                     "/lumen-server-ca.crt%2f..%2froot.key", "/lumen-server-ca.crt/root.key", "/lumen-server-ca.crt?file=root.key",
                     "/data/caddy/pki/authorities/local/root.key", "/intermediate.key"):
            self.assertNotIn("PRIVATE KEY", get(path)[2], path)

    def test_a_refused_space_report_does_not_end_the_installation(self):
        report = self.bin / "df"
        report.write_text("#!/bin/sh\necho 'df: Permission denied' >&2\nexit 1\n")
        report.chmod(0o755)
        result = self.run_installer("install", "--build")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_build_does_not_create_installation_keys(self):
        (self.root / "fail-build").touch()
        result = self.run_installer("install", "--build")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.data / ".lumen-install.json").exists())
        self.assertFalse(any("up" in call for call in self.calls()))

    def test_foreign_data_is_not_adopted(self):
        self.data.mkdir()
        (self.data / "foreign").write_text("keep")
        result = self.run_installer("install", "--build")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.data / "foreign").read_text(), "keep")
        self.assertFalse((self.data / ".env").exists())

    def test_old_source_entry_uses_the_same_launcher(self):
        result = self.run_installer(entry="install-source.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.data / "images.env").exists())

    def test_start_stops_everything_first_only_when_a_service_lost_the_network_of_api(self):
        self.assertEqual(self.run_installer("install", "--build").returncode, 0)
        shared = dict.fromkeys(("api", "code-runtime", "worker"), "net:[1]")
        cases = [
            (shared, ["up"]),  # healthy: no container is touched
            ({**shared, "api": "net:[2]"}, ["stop", "up"]),  # docker restart api
            ({**shared, "code-runtime": "net:[2]"}, ["stop", "up"]),  # compose restart api takes only worker along
            ({**shared, "worker": "net:[2]"}, ["stop", "up"]),
            ({"code-runtime": "net:[1]", "worker": "net:[1]"}, ["stop", "up"]),  # docker stop api
        ]
        for networks, steps in cases:
            (self.root / "networks").write_text(json.dumps(networks))
            (self.root / "calls.jsonl").unlink()
            result = self.run_installer("start")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([verb for call in self.calls() if call[0] == "compose"
                              for verb in ("stop", "up", "down", "rm") if verb in call], steps, networks)

    def test_password_link_runs_inside_the_api_of_this_installation(self):
        self.assertEqual(self.run_installer("install", "--build").returncode, 0)
        # The address may stand alone, as `lumen-backend password-link` takes it.
        for options, account in (((), []), (("--email", "a@example.org"), ["a@example.org"]),
                                 (("a@example.org",), ["a@example.org"])):
            (self.root / "calls.jsonl").unlink()
            result = self.run_installer("password-link", *options)
            self.assertEqual(result.returncode, 0, result.stderr)
            call = next(c for c in self.calls() if "password-link" in c and "exec" in c)
            self.assertEqual(call[call.index("exec"):], ["exec", "-T", "-e", "LUMEN_LANG=de", "api",
                                                         "/usr/local/bin/lumen-backend", "password-link", *account])
        for refused in (("password-link", "--nope"), ("password-link", "a@example.org", "b@example.org"),
                        ("status", "a@example.org")):
            self.assertNotEqual(self.run_installer(*refused).returncode, 0, refused)

    def test_own_lines_in_env_do_not_lock_the_launcher(self):
        self.assertEqual(self.run_installer("install", "--build").returncode, 0)
        env = self.data / ".env"
        env.write_text(env.read_text() + "LUMEN_JOB_CONCURRENCY=3\n")
        own = env.read_bytes()
        for action in ("status", "start", "stop", "install"):
            result = self.run_installer(action)
            self.assertEqual(result.returncode, 0, action + ": " + result.stderr)
        self.assertEqual(env.read_bytes(), own)
        # What Lumen derived stays checked; the refusal comes before Compose runs.
        env.write_text(env.read_text() + 'LUMEN_PORT="1"\n')
        (self.root / "calls.jsonl").unlink()
        result = self.run_installer("start")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("LUMEN_PORT", result.stderr)
        self.assertFalse(any(c[0] == "compose" and "up" in c for c in self.calls()))

    def updater(self, running=None, status="running"):
        """A configured update service next to a release package that brings the image NEW."""
        package = self.root / "package"
        package.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "deploy/container/updates", package / "updates")
        (package / "updater.image").write_text(NEW + "\n")
        for folder in ("updater", "updater-api"):
            (self.data / folder).mkdir(parents=True, exist_ok=True)
        for name in (".lumen-install.json", "compose.yaml", "updater/config.json", "updater-api/operation.lock"):
            (self.data / name).touch()
        if running:
            (self.root / "updater-container").write_text(status + " " + running)
        self.env.pop("DOCKER_HOST", None)
        (self.root / "calls.jsonl").unlink(missing_ok=True)
        return package / "updates"

    def start_updates(self, script):
        result = subprocess.run(["sh", str(script), "start", "--directory", str(self.data)],
                                env=self.env, capture_output=True, text=True, timeout=20)
        # A successor left over from a cut-off renewal is cleared on the way; only the service itself counts here.
        removed = [c for c in self.calls() if c[0] == "rm" and not c[-1].endswith("-next")]
        # The new image starts the service itself: `spawn <folder> <name> <image>`.
        started = [c[c.index("spawn") + 3] for c in self.calls() if "spawn" in c]
        return result, removed, started

    def test_updates_start_needs_the_settings_in_the_data_folder(self):
        # The update service has no compose file of its own: it takes over the installed one.
        script = self.updater(running=OLD)
        (self.data / "compose.yaml").unlink()
        result, removed, started = self.start_updates(script)
        self.assertNotEqual(result.returncode, 0)
        # The script is the one of a package here, so the hint names the command of the installed package.
        self.assertIn(f"sudo {script.parent.resolve()}/lumen install", result.stderr)
        self.assertEqual((removed, started), ([], []))

    def test_updates_start_replaces_an_update_service_of_another_image(self):
        for status in ("running", "restarting", "exited"):
            result, removed, started = self.start_updates(self.updater(running=OLD, status=status))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((removed, started), ([["rm", "-f", "lumen-server-updater"]], [NEW]), status)
            self.assertIn("ersetzt", result.stdout)
            self.assertIn(["rm", "-f", "lumen-server-updater-next"], self.calls())
        # The service of a release package is told where the package is, so that it can renew its programs.
        (spawn,) = [c for c in self.calls() if "spawn" in c]
        self.assertEqual(spawn[spawn.index("spawn") :],
                         ["spawn", str(self.data), "lumen-server-updater", NEW, "--package", str(self.root.resolve() / "package")])

    def test_updates_start_leaves_the_current_update_service_alone(self):
        result, removed, started = self.start_updates(self.updater(running=NEW))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((removed, started), ([], []))
        self.assertIn("läuft bereits", result.stdout)
        self.assertNotIn("gestartet", result.stdout)

    def test_updates_start_does_not_replace_the_service_during_a_switch(self):
        script = self.updater(running=OLD)
        with (self.data / "updater-api/operation.lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            result, removed, started = self.start_updates(script)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Ein Updatevorgang läuft", result.stderr)
        self.assertEqual((removed, started), ([], []))

    def test_the_launcher_waits_for_the_update_service_instead_of_failing(self):
        lock = self.data / "updater-api/operation.lock"
        lock.parent.mkdir(parents=True)
        with lock.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            release = threading.Timer(2, lambda: fcntl.flock(held, fcntl.LOCK_UN))
            release.start()
            result = self.run_installer("start")
            release.join()
        # What comes after the lock is not the question here; it only must not be the refusal.
        self.assertIn("warte", result.stdout)
        self.assertNotIn("Updatevorgang", result.stderr)

    def test_updates_start_keeps_the_old_service_when_the_new_image_is_not_there(self):
        script = self.updater(running=OLD)
        (self.root / "no-updater-image").touch()
        result, removed, started = self.start_updates(script)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((removed, started), ([], []))

    def test_updates_start_asks_again_when_the_download_of_the_new_image_breaks_off(self):
        self.no_waiting()
        script = self.updater(running=OLD)
        (self.root / "not-loaded").touch()
        (self.root / "broken-downloads").write_text("1")
        result, removed, started = self.start_updates(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in self.calls() if c[0] == "pull"], [["pull", NEW]] * 2)
        self.assertEqual((len(removed), started), (1, [NEW]))

    def test_package_image_wins_over_one_left_by_an_earlier_self_build(self):
        script = self.updater(running=OLD)
        (self.data / "updater.image").write_text(OLD + "\n")
        result, removed, started = self.start_updates(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(started, [NEW])

    def test_updates_start_rebuilds_a_self_built_update_service(self):
        self.updater()
        built = "lumen-server-updater:build-" + "a" * 64
        (self.data / "updater.image").write_text(built + "\n")
        (self.root / "updater-container").write_text("running " + built)
        (self.root / "updater-identity").write_text("b" * 64)
        result, removed, started = self.start_updates(ROOT / "deploy/container/updates")
        self.assertEqual(result.returncode, 0, result.stderr)
        rebuilt = "lumen-server-updater:build-" + "b" * 64
        self.assertEqual((len(removed), started), (1, [rebuilt]))
        self.assertEqual((self.data / "updater.image").read_text(), rebuilt + "\n")
        # A source tree is not a package: the service never writes into it.
        self.assertFalse(any("--package" in c for c in self.calls() if "spawn" in c))

    def configured_calls(self):
        return [c for c in self.calls() if c[:1] == ["run"] and "configure" in c]

    def test_updates_start_sets_the_service_up_from_what_the_package_brings(self):
        """A release package names its channel and key: no question, no login, no option."""
        script = self.updater()
        (self.data / "updater/config.json").unlink()
        (script.parent / "update-source.json").write_text("{}")
        (script.parent / "release.pub").write_text("key")
        result, removed, started = self.start_updates(script)
        self.assertEqual(result.returncode, 0, result.stderr)
        (call,) = self.configured_calls()
        rest = call[call.index("configure") :]
        self.assertEqual(rest, ["configure", str(self.data), "--package", "/run/package"])
        # It reads nothing from the terminal or from a piped script, and sees the package read-only.
        self.assertNotIn("-i", call)
        self.assertIn(f"{script.parent}:/run/package:ro", call)
        self.assertEqual(call[call.index("--network") + 1], "none")
        self.assertEqual(started, [NEW])

    def test_updates_configure_takes_a_channel_of_ones_own_and_asks_for_a_login_only_on_request(self):
        script = self.updater()
        public = self.root / "operator.pub"
        public.write_text("key")
        run = lambda *args: subprocess.run(["sh", str(script), "configure", "--directory", str(self.data), *args],
                                           env=self.env, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        result = run("--channel", "https://updates.example.test/release.json", "--registry", "images.example.test/lumen",
                     "--public-key", str(public))
        self.assertEqual(result.returncode, 0, result.stderr)
        (call,) = self.configured_calls()
        self.assertEqual(call[call.index("configure") :],
                         ["configure", str(self.data), "--package", "/run/package", "--channel", "https://updates.example.test/release.json",
                          "--registry", "images.example.test/lumen", "--public-key", "/run/release.pub"])
        self.assertIn(f"{public}:/run/release.pub:ro", call)
        self.assertNotIn("--login", call)
        # A login is typed at the host, in a terminal: without one nothing is configured.
        (self.root / "calls.jsonl").unlink()
        result = run("--login")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Terminal", result.stderr)
        self.assertEqual(self.configured_calls(), [])
        result = run("--public-key", str(self.root / "missing.pub"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.configured_calls(), [])

    def test_failed_service_start_is_not_reported_as_ready(self):
        (self.root / "fail-start").touch()
        result = self.run_installer("install", "--build")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("ist bereit", result.stdout)
        self.assertTrue((self.data / ".env").exists())

    def test_a_database_whose_first_setup_was_cut_off_is_set_up_anew(self):
        (self.root / "fail-start").touch()
        self.assertNotEqual(self.run_installer("install", "--build").returncode, 0)
        note = self.data / "database-unfinished"
        self.assertTrue(note.exists())
        # What a power cut leaves: some files, but no database that opens.
        (self.data / "db/18").mkdir()
        (self.data / "db/18/PG_VERSION").write_text("18")
        (self.root / "fail-start").unlink()
        result = self.run_installer("install", "--build")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(note.exists())
        self.assertEqual(len(list(self.data.glob("database-unfinished-*-18/PG_VERSION"))), 1)
        # Not inside the database folder: PostgreSQL does not start next to another database.
        self.assertEqual([p.name for p in (self.data / "db").iterdir()], ["18"])
        # A database that was ready once is never touched again.
        (self.data / "db/18/mine").write_text("data")
        self.assertEqual(self.run_installer("install", "--build").returncode, 0)
        self.assertEqual((self.data / "db/18/mine").read_text(), "data")

    def test_modified_image_manifest_is_not_executed(self):
        first = self.run_installer("install", "--build")
        self.assertEqual(first.returncode, 0, first.stderr)
        marker = self.root / "must-not-exist"
        (self.data / "images.env").write_text("touch " + str(marker) + "\n")
        result = self.run_installer("start")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(marker.exists())

    def release_package(self):
        """A release package as it is unpacked, and the command that installs it."""
        package = self.root / "package"
        package.mkdir()
        for name in ("lumen", "compose.yaml"):
            shutil.copyfile(ROOT / "deploy/container" / name, package / name)
        (package / "images.env").write_text(
            "".join(
                "LUMEN_"
                + name
                + "_IMAGE=registry.invalid/lumen/"
                + name.lower()
                + "@sha256:"
                + "a" * 64
                + "\n"
                for name in ("API", "WEB", "CODE_RUNTIME", "DB", "REST")
            )
        )
        (package / "installed-release.json").write_text("signed release of this package")
        return package, ["sh", str(package / "lumen"), "install", "--directory", str(self.data), "--no-open"]

    def no_waiting(self):
        (self.bin / "sleep").write_text("#!/bin/sh\n")
        (self.bin / "sleep").chmod(0o755)

    def test_a_download_that_breaks_off_is_tried_again(self):
        self.no_waiting()
        _package, base = self.release_package()
        (self.root / "not-loaded").touch()
        for broken, code in ((3, 18), (2, 0)):
            (self.root / "broken-downloads").write_text(str(broken))
            (self.root / "calls.jsonl").unlink(missing_ok=True)
            result = subprocess.run(base, env=self.env, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(result.stdout.count("Neuer Versuch"), 2)
            first = [c for c in self.calls() if "pull" in c][:3]
            self.assertEqual([c[:1] for c in first], [["pull"]] * 3, "the same image three times")
            self.assertEqual(len({c[-1] for c in first}), 1)

    def test_fixed_release_package_still_works_and_rejects_source_build(self):
        package, base = self.release_package()
        rejected = subprocess.run(
            base + ["--build"], env=self.env, capture_output=True, text=True, timeout=20
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertEqual(self.calls(), [])
        result = subprocess.run(base, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len([c for c in self.calls() if c[0] == "build"]), 0)
        self.assertIn(b"https://localhost:18443", (self.data / ".env").read_bytes())
        # The update service reads and writes the running version in the data folder.
        images, settings = self.data / "images.env", self.data / "compose.yaml"
        self.assertEqual(images.read_text(), (package / "images.env").read_text())
        self.assertEqual(settings.read_text(), (package / "compose.yaml").read_text())
        self.assertEqual((self.data / "installed-release.json").read_text(), "signed release of this package")
        # An update: new settings and new images in the data folder, here with a service that has an image of its own.
        updated = images.read_text().replace("a" * 64, "b" * 64) + "LUMEN_MEET_IMAGE=registry.invalid/meet@sha256:" + "b" * 64 + "\n"
        images.write_text(updated)
        newer = settings.read_text() + "# settings of the newer version\n"
        settings.write_text(newer)
        (self.data / "updater").mkdir()
        override = self.data / "compose.override.yaml"
        override.write_text("services: {}\n")
        for action in ("start", "install", "status"):
            (self.root / "calls.jsonl").unlink()
            again = subprocess.run(["sh", str(package / "lumen"), action, "--directory", str(self.data), "--no-open"],
                                   env=self.env, capture_output=True, text=True, timeout=20)
            self.assertEqual(again.returncode, 0, again.stderr)
            # Only an install, which a package would apply, says that the update service keeps the version, and where to update.
            self.assertEqual("Einstellungen → Verwaltung → Serverupdates" in again.stdout, action == "install", again.stdout)
            self.assertEqual(images.read_text(), updated, action + " rolled the update back")
            self.assertEqual(settings.read_text(), newer, action + " rolled the settings back")
            composed = [c for c in self.calls() if c[0] == "compose" and "--env-file" in c]
            self.assertTrue(composed and all(c[c.index("--env-file") + 1] == str(images) for c in composed))
            self.assertTrue(all([c[i + 1] for i, part in enumerate(c) if part == "-f"][:2] == [str(settings), str(override)]
                                for c in composed), composed)
            self.assertFalse(any("pull" in c for c in self.calls()))
        # Without an update service, installing a package brings its settings with its images.
        shutil.rmtree(self.data / "updater")
        done = subprocess.run(base, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(settings.read_text(), (package / "compose.yaml").read_text())
        self.assertEqual(override.read_text(), "services: {}\n")

    def test_web_probe_of_the_real_installer_answers(self):
        # The fake Docker above skips `probe`; this runs the real program, which once crashed here.
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'<div id="root"></div>')

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        done = subprocess.run([native_binary(), "container-install", "probe", "--origin",
                               f"http://127.0.0.1:{server.server_port}"], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_browser_opens_the_existing_one_time_setup_flow(self):
        opened = self.root / "opened-url"
        browser = self.bin / "xdg-open"
        browser.write_text('#!/bin/sh\nprintf "%s" "$1" > ' + str(opened) + "\n")
        browser.chmod(0o755)
        self.env["DISPLAY"] = "synthetic-display"
        result = self.run_installer("install", "--build", open_browser=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        end = time.monotonic() + 2
        while not opened.exists() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(opened.read_text().startswith("http://localhost:18080/#setup="))

    def test_non_kind_cluster_requires_an_explicit_registry_before_building(self):
        for name in ("kubectl", "helm"):
            path = self.bin / name
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        result = self.run_installer(
            "install", "--kubernetes", "--context", "existing-cluster", directory=False
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--registry", result.stderr)
        self.assertFalse(any(c[0] == "build" for c in self.calls()))
        self.assertFalse(self.data.exists())

    def test_registry_backend_publishes_only_own_images_and_encodes_setup_token(self):
        tools = {
            "helm": '#!/bin/sh\nprintf "%s\\n" "$@" >> ' + str(self.root / "helm-args") + "\n",
            "kubectl": """#!/bin/sh
printf '%s\\n' "$*" >> """ + str(self.root / "kubectl-args") + """
case "$*" in
 *'get secret'*) printf 'YSArJiU=';;
 *LUMEN_ORIGIN*) printf 'https://lumen.example.invalid';;
 *LUMEN_SETUP_TOKEN*) printf 'lumen-secret';;
esac
""",
        }
        for name, body in tools.items():
            path = self.bin / name
            path.write_text(body)
            path.chmod(0o755)
        result = self.run_installer(
            "install",
            "--kubernetes",
            "--context",
            "test-cluster",
            "--registry",
            "registry.invalid/team",
            directory=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        pushed = [args[-1] for args in self.calls() if args[0] == "push"]
        self.assertEqual(len(pushed), 4)
        self.assertTrue(all(value.startswith("registry.invalid/team/lumen-") for value in pushed))
        # Every image the chart takes from this source is set to what was published.
        helm = (self.root / "helm-args").read_text()
        for key, value in zip(("api", "web", "code", "backups"), pushed):
            self.assertIn("images." + key + "=" + value + "\n", helm)
        self.assertIn("#setup=%61%20%2b%26%25", result.stdout)
        # The check of the machine inside the cluster prints in the language of the launcher as well.
        self.assertIn("exec lumen-server-app-0 -c api -- env LUMEN_LANG=de /usr/local/bin/lumen-backend container-install preflight",
                      (self.root / "kubectl-args").read_text())
        self.assertFalse(self.data.exists())


if __name__ == "__main__":
    unittest.main()
