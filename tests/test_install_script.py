"""The installation command (install.sh) and the machine check of the package launcher, against synthetic tools.

Nothing here reaches the network, Docker, apt, a registry or a real installation: curl reads files, every other tool the
script starts is a stand-in in a folder of its own that is the whole PATH.
"""

import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "install.sh"
LAUNCHER = ROOT / "deploy/container/lumen"
LINK = "https://10.9.8.7/#setup=0123abcd"
TEST_IMAGES = "".join(f"LUMEN_{role}_IMAGE=registry.test/x@sha256:{'a' * 64}\n"
                      for role in ("API", "WEB", "CODE_RUNTIME", "DB", "REST"))
# A stand-in for the certificate of Lumen's own authority, and its fingerprint as both programs print it.
DER = bytes(range(256)) * 2
PEM = "-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(DER).decode() + "-----END CERTIFICATE-----\n"
FINGERPRINT = ":".join(f"{byte:02X}" for byte in hashlib.sha256(DER).digest())

UPDATES = ROOT / "deploy/container/updates"
GERMAN, ENGLISH = "de_DE.UTF-8", "C"
RAM_GB = 4  # Expected capacity in both guides and at the boundary of the machine check.
RESERVE_IP = {
    "de": "Die IP-Adresse %s muss gleich bleiben, sonst findest du Lumen nach einem Neustart nicht mehr. Zu Hause vergibst du sie im Router fest.",
    "en": "The IP address %s must stay the same, or you will not find Lumen after a restart. At home, reserve it in your router.",
}
# The three programs a beginner reads, with the files whose messages belong to each table.
PROGRAMS = {"install.sh": (INSTALL,), "lumen": (LAUNCHER, ROOT / "deploy/container/kubernetes.sh"), "updates": (UPDATES,)}
TABLE_LINE = re.compile(r"^\s+(de|en)\.([a-z0-9_]+)\) fmt='([^']*)'\s*;;\s*$")
# Docker prints these two itself, in English, and two messages quote them.
QUOTED = ("port is already allocated", "address already in use")
GERMAN_WORDS = re.compile(r"\b(der|die|das|und|nicht|ist|wird|mit|dem|den|ein|eine|einen|noch|einmal|oder|für|zu|bei|dann|danach|nur|sind|fehlt)\b")
ENGLISH_WORDS = re.compile(r"\b(the|and|not|is|are|with|then|again|this|your|for|to|of|or|it|an)\b")


def table(path):
    """The message table of a program: {"de": {key: printf format}, "en": {...}}. Every line of it must be well formed."""
    messages = {"de": {}, "en": {}}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if re.match(r"^\s+(de|en)\.", line):
            found = TABLE_LINE.match(line)
            assert found, f"{path.name}:{number}: not a table line: {line[:70]}"
            language, key, fmt = found.groups()
            assert key not in messages[language], f"{path.name}:{number}: {key} twice"
            messages[language][key] = fmt
    return messages


def merged(program):
    result = {"de": {}, "en": {}}
    for path in PROGRAMS[program]:
        for language, messages in table(path).items():
            result[language].update(messages)
    return result


def render(fmt, *values):
    """What printf makes of a format of the table (only %s and \\n are allowed in it)."""
    for value in values:
        fmt = fmt.replace("%s", value, 1)
    return fmt.replace("%s", "VALUE").replace("\\n", "\n")


def foreign(program, output, language):
    """Pieces of messages of the other language that appear in the output (pieces both languages share do not count)."""
    other = "en" if language == "de" else "de"
    messages = merged(program)
    own = "\n".join(render(fmt) for fmt in messages[language].values())
    pieces = {piece.strip() for fmt in messages[other].values() for piece in re.split(r"%s|\\n", fmt) if len(piece.strip()) >= 12}
    return sorted(piece for piece in pieces if piece in output and piece not in own)


# Real tools the script and the stand-in launcher need.
REAL = ("bash", "sh", "curl", "tar", "gzip", "sha256sum", "mktemp", "rm", "ls", "mkdir", "sed", "head", "cat", "env", "dirname", "touch", "pwd", "grep", "base64", "tr", "ln")

# One line per call goes to $FIXTURE_LOG, with the folder the call ran in.
STUBS = {
    "uname": 'case $1 in -m) echo x86_64 ;; -s) echo "${FIXTURE_SYSTEM:-Linux}" ;; -r) echo "${FIXTURE_KERNEL:-6.12.0}" ;; esac',
    "id": 'case $1 in -u) echo "${FIXTURE_UID:-0}" ;; -nG) echo "${FIXTURE_GROUPS:-users}" ;; esac',
    "ip": '[ -z "${FIXTURE_NO_ROUTE:-}" ] || exit 2; echo "1.1.1.1 via 10.9.8.1 dev eth0 src 10.9.8.7 uid 0"',
    "docker": 'echo "docker $*" >> "$FIXTURE_LOG"; [ "$1 $2" = "compose version" ] && [ -e "$FIXTURE_DOCKER" ]',
    "apt-get": 'echo "apt-get $*" >> "$FIXTURE_LOG"; [ -z "${FIXTURE_APT_FAIL:-}" ] || exit 1; '
               'case "$*" in *docker.io*) touch "$FIXTURE_DOCKER" ;; *"install -y curl"*) ln -s "$FIXTURE_CURL" "${0%/*}/curl" ;; esac',
    # Ubuntu has the package docker-compose-v2, Debian does not.
    "apt-cache": '[ -n "${FIXTURE_DEBIAN:-}" ] || echo "Package: $2"',
    # Present: the PATH is complete and the script leaves it alone, so no real tool of this computer gets into reach.
    "ldconfig": 'exit 0',
    "systemctl": 'echo "systemctl $*" >> "$FIXTURE_LOG"',
}
# Stand-ins that run what they are given as the "administrator". sudo -n works only without a password.
SUDO = 'echo "sudo $1" >> "$FIXTURE_LOG"; if [ "$1" = -n ]; then [ -z "${FIXTURE_SUDO_PASSWORD:-}" ]; exit; fi; FIXTURE_UID=0 exec "$@"'
# Like su on Debian, it replaces the language of the user with that of the system.
SU = 'echo "su $1 $2 $3 $5 $6" >> "$FIXTURE_LOG"; code=$4; shift 6; LANG=C FIXTURE_UID=0 exec bash -c "$code" "$@"'

# The launcher of the package. `install` reads its standard input to the end, as a child of a piped script might.
PACKAGE_LAUNCHER = r'''#!/bin/sh
echo "lumen $* (in $PWD)" >> "$FIXTURE_LOG"
case "$1" in
 check) echo "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" > "$FIXTURE_LOG.language"
  [ -z "${FIXTURE_CHECK_FAIL:-}" ] || { echo 'Lumen: Dem Prozessor fehlt SSE4.2, das Lumen braucht.' >&2; exit 1; } ;;
 install) cat >/dev/null; mkdir -p instance; [ -z "${FIXTURE_INSTALL_FAIL:-}" ] || { echo 'Lumen: Ein Dienst ist nicht gestartet.' >&2; exit 1; }
  case "$*" in *--email*) tls=me@example.org ;; *) tls=internal ;; esac
  printf 'LUMEN_TLS="%s"\nLUMEN_ORIGIN="%s"\n' "$tls" "${3%/}" > instance/.env
  echo "closing steps left to install.sh: ${LUMEN_INSTALL_SH:-no}" >> "$FIXTURE_LOG" ;;
 certificate) cat certificate.pem ;;
 updates) [ -z "${FIXTURE_UPDATES_FAIL:-}" ] || { echo 'Lumen Updates: kein Zugriff auf die Registry.' >&2; exit 1; } ;;
 link) [ -z "${FIXTURE_LINK_FAIL:-}" ] || exit 1
  sed -n 's|^LUMEN_ORIGIN="\(.*\)"$|\1/#setup=0123abcd|p' instance/.env ;;
esac
'''


def package(files=None):
    """The archive of a package as `container_release.pack` writes it, with a stand-in launcher."""
    files = files or {"lumen": PACKAGE_LAUNCHER.encode(), "certificate.pem": PEM.encode(), "images.env": b"LUMEN_API_IMAGE=registry.test/x@sha256:" + b"a" * 64 + b"\n"}
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo("lumen-server/" + name)
            info.size = len(data)
            info.mode = 0o755 if name == "lumen" else 0o644
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def with_machine_files(script, root):
    """Redirect only fixed system file names in the disposable copy, never the real machine."""
    return (script.read_text().replace("/etc/os-release", str(root / "os-release")).replace("/proc/meminfo", str(root / "meminfo"))
            .replace("/etc/containerd/config.toml", str(root / "containerd.toml")))


def release_tool():
    spec = importlib.util.spec_from_file_location("container_release", ROOT / "deploy/container_release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# What the images of a package take in these tests, in bytes: together 8 GB in containerd's store, which keeps the packed
# layers beside the unpacked ones, and 6 GB in Docker's own; OpenCode about 0.4 GB.
IMAGE_BYTES = {"api": 3_900_000_000, "web": 200_000_000, "code_runtime": 2_000_000_000, "db": 600_000_000, "rest": 100_000_000,
               "updater": 1_200_000_000}
GIB = 1024 * 1024  # in KiB, as df counts


def download_sizes():
    """The file as the release tool writes it for a package of these images."""
    images = {role: f"registry.test/{role}@sha256:{'a' * 64}" for role in IMAGE_BYTES}
    def measure(ref):
        kept = IMAGE_BYTES[ref.split("/")[1].split("@")[0]]
        return kept * 3 // 4, kept
    return release_tool().download_sizes(images, measure=measure)


# `df -Pk FOLDER`: the folder of Docker lies on one disk, everything else (the data folder) on another, unless FIXTURE_ONE_DISK.
DF = r"""#!/bin/sh
[ -z "$FIXTURE_NO_DF" ] || exit 1
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
case "$2" in
 /var/lib/*|*/docker-store*|*/containerd-store*) echo "/dev/system 100000000 1 ${FIXTURE_FREE:-90000000} 1% /";;
 *) if [ -n "$FIXTURE_ONE_DISK" ]; then echo "/dev/system 100000000 1 ${FIXTURE_FREE:-90000000} 1% /"
    else echo "/dev/data 200000000 1 ${FIXTURE_DATA_FREE:-90000000} 1% /srv"; fi;;
esac
"""


class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lumen-install-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in REAL:
            if found := shutil.which(name):
                (self.bin / name).symlink_to(found)
        for name, body in STUBS.items():
            self.stub(name, body)
        self.log = self.root / "calls.log"
        self.log.touch()
        self.release = self.root / "release"
        self.release.mkdir()
        self.directory = self.root / "srv-lumen"
        self.install = self.root / "install.sh"
        self.install.write_text(with_machine_files(INSTALL, self.root))
        self.publish(package())

    def stub(self, name, body):
        (self.bin / name).write_text("#!/bin/sh\n" + body + "\n")
        (self.bin / name).chmod(0o755)

    def publish(self, archive, sums=None):
        name = "lumen-server-0123456789ab.tar.gz"
        (self.release / name).write_bytes(archive)
        (self.release / "SHA256SUMS").write_text(sums if sums is not None else hashlib.sha256(archive).hexdigest() + "  " + name + "\n")

    def run_script(self, *arguments, piped=False, extra=None, docker=False, language=GERMAN, terminal=False):
        """Runs install.sh as root with stand-in tools; `piped` feeds the script through a pipe like wget | bash.
        Without `terminal` there is none, whatever the test itself runs in."""
        env = {
            "PATH": str(self.bin), "HOME": str(self.root / "home"), "TMPDIR": str(self.root), "LANG": language,
            "FIXTURE_LOG": str(self.log), "FIXTURE_DOCKER": str(self.root / "docker-installed"), **(extra or {}),
        }
        if docker:
            (self.root / "docker-installed").touch()
        options = ["--package-url", "file://" + str(self.release), "--directory", str(self.directory), *arguments]
        if piped:
            command, data = ["bash", "-s", "--", *options], self.install.read_bytes() + b"\necho SENTINEL-AFTER-THE-SCRIPT\n"
        else:
            command, data = ["bash", str(self.install), *options], None
        # Without a pipe nothing is there to read: a child that waits for input must not hang the test.
        open_terminal = None
        if terminal:
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            name = os.ttyname(slave)
            # The first terminal a new session opens becomes its own (/dev/tty).
            def open_terminal():
                # A person's own shell leads her terminal and outlives the script. Here the script leads it, and the hangup
                # at its end would stop the browser it has just started.
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                os.close(os.open(name, os.O_RDWR))
        return subprocess.run(command, input=data, stdin=None if data else subprocess.DEVNULL, env=env, capture_output=True, text=False,
                              timeout=60, start_new_session=True, preexec_fn=open_terminal)

    def calls(self):
        return self.log.read_text().splitlines()

    def text(self, result, language="de"):
        """Everything the script printed; it must not contain a piece of a message of the other language."""
        output = (result.stdout + result.stderr).decode()
        self.assertEqual(foreign("install.sh", output, language), [], output)
        return output

    def test_the_syntax_of_both_scripts_is_valid(self):
        for command, path in (("bash", INSTALL), ("sh", LAUNCHER), ("sh", UPDATES), ("sh", ROOT / "deploy/container/kubernetes.sh")):
            subprocess.run([command, "-n", str(path)], check=True)

    def test_one_command_installs_checks_first_and_prints_the_link_last(self):
        self.stub("sudo", SUDO)
        result = self.run_script()
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        calls = self.calls()
        # In order: machine check, Docker from Ubuntu, setup of Lumen with the address of this machine, update service, link.
        steps = [call.split(" (in ")[0] for call in calls]
        self.assertEqual(steps[0], "lumen check")
        self.assertEqual(steps[1], "docker compose version")
        self.assertIn("apt-get -o DPkg::Lock::Timeout=300 -qq update", steps)
        self.assertIn("apt-get -o DPkg::Lock::Timeout=300 -qq install -y docker.io docker-compose-v2", steps)
        self.assertIn("systemctl enable --now docker", steps)
        self.assertEqual([s for s in steps if s.startswith("lumen ")],
                         ["lumen check", "lumen install --origin https://10.9.8.7 --no-open", "lumen updates start", "lumen link",
                          "lumen certificate"])
        self.assertIn("closing steps left to install.sh: 1", calls)
        self.assertLess(steps.index("lumen check"), steps.index("apt-get -o DPkg::Lock::Timeout=300 -qq update"))
        self.assertTrue(all(call.endswith(f"(in {self.directory})") for call in calls if call.startswith("lumen ") and "check" not in call))
        # One block at the end: open, click through the warning, set up the device; no command to type.
        self.assertEqual(output.split("\n\n")[-1].splitlines(), [
            "Lumen läuft. So geht es weiter:",
            "1. Öffne diese Adresse im Browser:",
            "   " + LINK,
            "2. Der Browser warnt, weil Lumen sein Zertifikat selbst ausstellt. Klicke auf „Erweitert“ und dann auf „Weiter“.",
            "3. Klicke auf der Seite auf „Dieses Gerät einrichten“. Danach warnt er nicht mehr.",
            "Fingerabdruck des Zertifikats (SHA-256), zum Vergleichen:",
            FINGERPRINT,
            "Der Link ist nur für dich bestimmt.",
            RESERVE_IP["de"] % "10.9.8.7",
            f"Verwalten: sudo {self.directory}/lumen status | logs | stop | start"])
        self.assertNotIn("lumen certificate", output)
        self.assertTrue((self.directory / "instance").is_dir() and (self.directory / "images.env").is_file())
        # Nothing of the download is left behind.
        self.assertEqual([p.name for p in self.root.glob("lumen-install.*")], [])

    def test_an_own_domain_passes_address_and_email_on_and_needs_no_certificate_hint(self):
        result = self.run_script("--origin", "https://lumen.example.org", "--email", "me@example.org", docker=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("lumen install --origin https://lumen.example.org --no-open --email me@example.org", "\n".join(self.calls()))
        self.assertNotIn("apt-get", "\n".join(self.calls()), "Docker is there: nothing is installed")
        self.assertIn("Lumen läuft. Hier einrichten: https://lumen.example.org/#setup=0123abcd", output)
        for gone in ("Zertifikat", "Fingerabdruck", "Dieses Gerät einrichten", "Router"):
            self.assertNotIn(gone, output)
        self.assertNotIn("lumen certificate", "\n".join(self.calls()))

    def test_a_repeated_call_keeps_the_address_the_installation_has(self):
        # What the updates page asks for: the plain command, on a server with its own domain (or another IP by now).
        self.assertEqual(self.run_script(docker=True).returncode, 0)
        (self.directory / "instance/.env").write_text('LUMEN_ORIGIN="https://lumen.example.org"\n')
        self.log.write_text("")
        result = self.run_script(docker=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("lumen install --origin https://lumen.example.org --no-open (in", "\n".join(self.calls()))
        self.assertIn("1. Öffne diese Adresse im Browser:\n   https://lumen.example.org\n", output)
        self.assertNotIn("Router", output)

    def test_reserve_the_actual_ip_before_setup_and_again_at_the_end(self):
        for lang, locale in (("de", GERMAN), ("en", ENGLISH)):
            for args, ip in (((), "10.9.8.7"), (("--origin", "https://192.0.2.8:9443/"), "192.0.2.8")):
                with self.subTest(lang=lang, ip=ip):
                    self.directory = self.root / f"{lang}-{ip}"
                    result = self.run_script(*args, piped=True, docker=True, language=locale)
                    output = self.text(result, lang)
                    self.assertEqual(result.returncode, 0, output)
                    link = (args[1].rstrip("/") if args else "https://10.9.8.7") + "/#setup=0123abcd"
                    self.assertIn(link, output)
                    hint = RESERVE_IP[lang] % ip
                    self.assertEqual(output.count(hint), 2, output)
                    self.assertLess(output.index(hint), output.index(merged("install.sh")[lang]["setup_running"].split("%s")[0]))
                    self.assertGreater(output.rindex(hint), output.index(link))

    def test_repeated_setup_names_the_saved_ip_not_the_current_route(self):
        (self.directory / "instance").mkdir(parents=True)
        (self.directory / "lumen").touch()
        (self.directory / "instance/.env").write_text('LUMEN_ORIGIN="https://192.0.2.9"\n')
        result = self.run_script(docker=True, extra={"FIXTURE_NO_ROUTE": "1"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self.text(result).count(RESERVE_IP["de"] % "192.0.2.9"), 2)
        self.assertIn("https://192.0.2.9/#setup=0123abcd", self.text(result))

    def test_a_conflicting_address_never_gets_a_reservation_hint(self):
        self.assertEqual(self.run_script("--origin", "https://192.0.2.10", docker=True).returncode, 0)
        saved = self.directory / "instance/.env"
        before = saved.read_text()
        result = self.run_script("--origin", "https://192.0.2.20", docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ohne --origin", self.text(result))
        self.assertNotIn("192.0.2.20", self.text(result))
        self.assertEqual(saved.read_text(), before)

    def test_piped_installer_and_real_launcher_warn_once_and_finish_on_wsl2(self):
        # Real check, install and link. Only Docker, the update service and the host are synthetic.
        for name in ("cp", "mv"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.stub("nproc", "echo 2")
        (self.bin / "grep").unlink()
        self.stub("grep", f'case "$*" in "-qw sse4_2 /proc/cpuinfo"|"-qw avx2 /proc/cpuinfo") exit 0;; esac\nexec {shutil.which("grep")} "$@"')
        self.stub("docker", PackageHintTests.DOCKER.replace("@STATE@", str(self.root)))
        (self.root / "meminfo").write_text("MemTotal: 2097152 kB\n")
        self.publish(package({
            "lumen": with_machine_files(LAUNCHER, self.root).encode(),
            "images.env": TEST_IMAGES.encode(), "compose.yaml": b"", "updates": b"exit 0\n",
        }))
        (self.root / "root.crt").write_text(PEM)
        result = self.run_script(piped=True, extra={"FIXTURE_KERNEL": "6.18.0-microsoft-standard-WSL2"})
        output = self.text(result)
        self.assertTrue((self.root / "origin").exists(), "prepare must receive the address on a fresh installation")
        self.assertEqual((self.root / "origin").read_text().strip(), "https://10.9.8.7")
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(output.count("WSL2"), 1, output)
        self.assertEqual(output.count(f"{RAM_GB} GB Arbeitsspeicher"), 1, output)
        self.assertNotIn("Router", output)
        self.assertLess(output.index("WSL2"), output.index("Die Einrichtung läuft"))
        self.assertIn(LINK, output)

    def test_piped_like_curl_nothing_the_script_starts_reads_the_rest_of_it(self):
        result = self.run_script(piped=True, docker=True)
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertIn("1. Öffne diese Adresse im Browser:\n   " + LINK, self.text(result))
        self.assertIn("SENTINEL-AFTER-THE-SCRIPT", self.text(result))

    def open_browser(self, *arguments, screen=None, person=True, language=GERMAN, **fixtures):
        """Runs the command in a session with a screen and a stand-in browser; returns the result and what was opened."""
        opened = self.root / "opened"
        opened.unlink(missing_ok=True)
        self.stub("sudo", SUDO)
        self.stub("xdg-open", f'printf "%s\\n" "$@" >> "{opened}"')
        extra = {"DISPLAY": ":0"} if screen is None else screen
        if person:
            extra = {**extra, "FIXTURE_UID": "1000"}
        result = self.run_script(*arguments, extra={**extra, **fixtures}, language=language)
        # The browser is started in the background: give it its moment before saying that nothing was opened.
        end = time.monotonic() + 1
        while not (opened.exists() and opened.read_text()) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(list(self.root.glob("lumen-link.*")), [], "the hand-over folder is gone again")
        return result, opened.read_text().splitlines() if opened.exists() else []

    def test_on_a_computer_with_a_screen_the_setup_link_opens_in_the_browser_of_the_person(self):
        for screen in ({"DISPLAY": ":0"}, {"WAYLAND_DISPLAY": "wayland-0"}):
            with self.subTest(screen=screen):
                result, opened = self.open_browser(screen=screen)
                output = self.text(result)
                self.assertEqual(result.returncode, 0, output)
                self.assertEqual(opened, [LINK])
                # The link stays as text, and the last sentence says what happens now and, as the browser is about to
                # cover the window, how to get past its warning, in the words of the step that says it.
                self.assertIn("   " + LINK, output)
                last = result.stdout.decode().strip().splitlines()[-1]
                for word in ("„Erweitert“", "„Weiter“"):
                    self.assertIn(word, merged("install.sh")["de"]["step_warning"])
                    self.assertIn(word, last)

    def test_with_an_own_domain_the_browser_opens_without_a_word_about_a_warning(self):
        result, opened = self.open_browser("--origin", "https://lumen.example.org", "--email", "me@example.org")
        self.assertEqual(opened, ["https://lumen.example.org/#setup=0123abcd"], self.text(result))
        self.assertEqual(result.stdout.decode().strip().splitlines()[-1], merged("install.sh")["de"]["opening"])
        self.assertNotIn("Erweitert", self.text(result))

    def test_the_link_opens_for_the_sign_in_too_and_when_only_the_update_service_failed(self):
        self.assertEqual(self.open_browser()[1], [LINK])
        # A second call: without an account yet the link sets one up, with one it shows the sign-in.
        self.assertEqual(self.open_browser()[1], [LINK])
        shutil.rmtree(self.directory)
        result, opened = self.open_browser(FIXTURE_UPDATES_FAIL="1")
        self.assertEqual((result.returncode, opened), (1, [LINK]), self.text(result))

    def test_no_browser_without_a_screen_of_ones_own(self):
        cases = {
            "server without a screen": dict(screen={}),
            "over SSH with a forwarded screen": dict(screen={"DISPLAY": "localhost:10.0", "SSH_CONNECTION": "10.9.8.2 5 10.9.8.7 22"}),
            "signed in as root, where a browser does not start": dict(person=False),
        }
        for name, case in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.directory, ignore_errors=True)
                result, opened = self.open_browser(**case)
                output = self.text(result)
                self.assertEqual((result.returncode, opened), (0, []), output)
                self.assertIn(LINK, output)
                self.assertNotIn("Lumen öffnet die Adresse", output)

    def test_a_failed_setup_opens_nothing_and_stays_a_failure(self):
        result, opened = self.open_browser(FIXTURE_INSTALL_FAIL="1")
        self.assertEqual(opened, [])
        self.assertEqual(result.returncode, 1, self.text(result))

    def test_the_browser_also_opens_where_su_takes_the_place_of_sudo(self):
        self.stub("su", SU)
        opened = self.root / "opened"
        self.stub("xdg-open", f'printf "%s\\n" "$@" >> "{opened}"')
        result = self.run_script(extra={"DISPLAY": ":0", "FIXTURE_UID": "1000"}, terminal=True)
        end = time.monotonic() + 1
        while not (opened.exists() and opened.read_text()) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).decode())
        self.assertEqual(opened.read_text().splitlines(), [LINK])

    def test_the_link_of_the_administrator_part_can_be_read_by_the_person_and_nobody_else(self):
        # root writes the file, the person reads it. The stand-ins stay one user, so the modes have to say it: a file
        # that others may read, in a folder that only the person enters.
        modes = self.root / "modes"
        self.stub("sudo", '[ "$1" = -n ] && exit 0; FIXTURE_UID=0 "$@"; rc=$?\n'
                          f'{shutil.which("stat")} -c %a "$TMPDIR"/lumen-link.* "$TMPDIR"/lumen-link.*/link > "{modes}"; exit $rc')
        self.stub("xdg-open", "")
        result = self.run_script(extra={"DISPLAY": ":0", "FIXTURE_UID": "1000"})
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertEqual(modes.read_text().split(), ["700", "644"])

    def test_without_a_way_to_administrator_rights_nothing_happens(self):
        for terminal in (False, True):
            result = self.run_script(extra={"FIXTURE_UID": "1000"}, terminal=terminal)
            self.assertEqual(result.returncode, 1)
            self.assertIn("Administratorrechte", self.text(result))
            self.assertEqual(self.calls(), [])
            self.assertFalse(self.directory.exists())
        # A password would be needed, and there is no terminal to type it at.
        self.stub("sudo", SUDO)
        self.stub("su", SU)
        result = self.run_script(extra={"FIXTURE_UID": "1000", "FIXTURE_SUDO_PASSWORD": "1", "FIXTURE_GROUPS": "anna sudo"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("Administratorrechte", self.text(result))
        self.assertEqual(self.calls(), ["sudo -n"])

    def test_a_normal_user_runs_the_piped_script_again_as_administrator_with_the_same_options(self):
        self.stub("sudo", SUDO)
        self.directory = self.root / "srv lumen"
        result = self.run_script("--origin", "https://lumen.example.org", "--email", "me@example.org", extra={"FIXTURE_UID": "1000"},
                                 piped=True, docker=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("Lumen läuft. Hier einrichten: https://lumen.example.org/#setup=0123abcd", output)
        self.assertIn(f"lumen install --origin https://lumen.example.org --no-open --email me@example.org (in {self.directory})", self.calls())
        self.assertEqual([c for c in self.calls() if c.startswith("sudo")], ["sudo -n", "sudo bash"])
        self.assertNotIn("Passwort", output, "sudo asks for none here")

    def test_the_password_is_asked_for_by_sudo_or_where_there_is_none_by_su(self):
        self.stub("su", SU)
        asked = {"FIXTURE_UID": "1000", "FIXTURE_SUDO_PASSWORD": "1"}
        # Debian with a root password: no sudo at all.
        result = self.run_script(extra=asked, piped=True, docker=True, terminal=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("Passwort für „root“", output)
        self.assertIn("su -s /bin/bash -c -- root", self.calls())
        self.assertIn(f"Verwalten: Als Administrator (root) anmelden, dann {self.directory}/lumen status", output)
        self.assertNotIn("sudo ", output)
        self.assertEqual((self.root / "calls.log.language").read_text().strip(), GERMAN, "./lumen speaks the language of the user")
        self.assertIn("1. Öffne diese Adresse im Browser:\n   " + LINK, output)
        # sudo is there, but this user may not use it.
        self.stub("sudo", SUDO)
        self.log.write_text("")
        result = self.run_script(extra=asked, docker=True, terminal=True)
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertIn("su -s /bin/bash -c -- root", self.calls())
        self.assertNotIn("Verwalten: sudo", self.text(result))
        # Ubuntu Desktop: the user types the own password.
        self.log.write_text("")
        result = self.run_script(extra={**asked, "FIXTURE_GROUPS": "anna adm sudo users"}, docker=True, terminal=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("Tippe dein Passwort ein", output)
        self.assertEqual([c for c in self.calls() if c.startswith("su")], ["sudo -n", "sudo bash"])

    def test_a_system_without_curl_gets_it_before_the_download(self):
        curl = os.readlink(self.bin / "curl")
        (self.bin / "curl").unlink()
        result = self.run_script(extra={"FIXTURE_CURL": curl})
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertEqual(self.calls()[:2], ["apt-get -o DPkg::Lock::Timeout=300 -qq update",
                                            "apt-get -o DPkg::Lock::Timeout=300 -qq install -y curl ca-certificates"])

    def test_debian_gets_docker_compose_under_its_name_there(self):
        (self.root / "os-release").write_text('ID=debian\nVERSION_ID="13"\n')
        self.stub("apt-cache", '[ "$2" != docker-compose ] || echo "Version: 2.26.1-1"')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertIn("apt-get -o DPkg::Lock::Timeout=300 -qq install -y docker.io docker-compose", self.calls())

    def test_debian_legacy_compose_is_not_the_docker_plugin(self):
        (self.root / "os-release").write_text('ID=debian\nVERSION_ID="12"\n')
        self.stub("docker-compose", "echo docker-compose version 1.29.2")
        self.stub("docker", 'echo "docker $*" >> "$FIXTURE_LOG"; exit 1')
        for lang, locale, source in (("de", GERMAN, "Paketquelle"), ("en", ENGLISH, "repository")):
            with self.subTest(lang=lang):
                result = self.run_script(language=locale, extra={"FIXTURE_DEBIAN": "1"})
                output = self.text(result, lang)
                self.assertEqual(result.returncode, 1, output)
                for part in ("docker compose", "docker-compose", "docker-compose-plugin", source, "Debian"):
                    self.assertIn(part, output)
                self.assertNotIn("lumen install", "\n".join(self.calls()))

    def test_apt_does_not_install_the_standalone_compose_package(self):
        (self.root / "os-release").write_text('ID=debian\nVERSION_ID="12"\n')
        self.stub("apt-cache", '[ "$2" != docker-compose ] || echo "Version: 1.29.2-3"')
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("docker-compose-plugin", self.text(result))
        self.assertNotIn("install -y docker.io", "\n".join(self.calls()))

    def test_arch_with_only_the_compose_executable_still_names_the_arch_packages(self):
        (self.bin / "apt-get").unlink()
        (self.bin / "docker").unlink()
        self.stub("docker-compose", "exit 0")
        (self.root / "os-release").write_text("ID=arch\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Die Pakete heißen docker und docker-compose.", self.text(result))
        self.assertNotIn("Debian", self.text(result))

    def test_no_sudo_in_the_closing_commands_even_if_the_update_service_fails(self):
        result = self.run_script(language=ENGLISH, docker=True, extra={"FIXTURE_UPDATES_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        output = self.text(result, "en")
        self.assertNotIn("sudo ", output)
        self.assertIn("Sign in as administrator (root)", output)
        self.assertIn(f"{self.directory}/lumen updates start", output)

    def test_no_sudo_in_the_command_for_a_missing_link(self):
        result = self.run_script(docker=True, extra={"FIXTURE_LINK_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"Als Administrator (root) anmelden, dann {self.directory}/lumen link", self.text(result))

    def test_a_wrong_checksum_installs_nothing(self):
        self.publish(package(), sums="0" * 64 + "  lumen-server-0123456789ab.tar.gz\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Prüfsumme", self.text(result))
        self.assertIn("nichts installiert", self.text(result))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.directory.exists(), "nothing is unpacked before the sum is right")

    def test_a_damaged_list_of_sums_installs_nothing(self):
        for bad in ("not a sum\n", "A" * 64 + "  lumen-server-0123456789ab.tar.gz\n", "0" * 64 + "  ../../etc/passwd\n", "0" * 64 + "  other.tar.gz\n"):
            self.publish(package(), sums=bad)
            result = self.run_script()
            self.assertEqual(result.returncode, 1, bad)
            self.assertIn("SHA256SUMS ist ungültig", self.text(result), bad)
        self.assertEqual(self.calls(), [])

    def test_without_network_the_message_names_the_file_and_what_to_do(self):
        shutil.rmtree(self.release)
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("SHA256SUMS ließ sich nicht laden. Internetverbindung prüfen", self.text(result))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.directory.exists())

    def test_a_machine_that_cannot_run_lumen_is_refused_before_docker_is_installed(self):
        result = self.run_script(extra={"FIXTURE_CHECK_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("fehlt SSE4.2", self.text(result))
        self.assertEqual([c.split(" (in ")[0] for c in self.calls()], ["lumen check"])

    def test_windows_and_mac_are_explained_before_asking_for_a_password_or_downloading(self):
        for system in ("Darwin", "MINGW64_NT-10.0", "CYGWIN_NT-10.0"):
            for lang, locale in (("de", GERMAN), ("en", ENGLISH)):
                with self.subTest(system=system, lang=lang):
                    result = self.run_script(extra={"FIXTURE_SYSTEM": system, "FIXTURE_UID": "1000"}, language=locale, piped=True)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(self.text(result, lang), "Lumen: " + merged("lumen")[lang]["linux_only"] + "\n")
                    self.assertEqual(self.calls(), [])
                    self.assertFalse(self.directory.exists())

    def test_docker_that_cannot_be_installed_is_reported_and_nothing_is_set_up(self):
        result = self.run_script(extra={"FIXTURE_APT_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("Docker ließ sich nicht installieren", self.text(result))
        self.assertNotIn("lumen install", "\n".join(self.calls()))

    def test_without_apt_and_without_docker_it_says_so(self):
        (self.bin / "apt-get").unlink()
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("kein apt-get", self.text(result))

    def test_without_apt_it_names_known_packages_and_never_guesses_a_command(self):
        (self.bin / "apt-get").unlink()
        for system in ("arch", "cachyos", "unknown"):
            (self.root / "os-release").write_text(f'ID="{system}"\n')
            for lang, locale in (("de", GERMAN), ("en", ENGLISH)):
                with self.subTest(system=system, lang=lang):
                    result = self.run_script(language=locale)
                    output = self.text(result, lang)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("Docker und Docker Compose fehlen" if lang == "de" else "Docker and Docker Compose are missing", output)
                    self.assertEqual("docker-compose" in output, system != "unknown", output)
                    self.assertNotIn("sudo", output)
                    self.assertNotIn("lumen install", "\n".join(self.calls()))

    def test_missing_checksum_tool_does_not_suggest_an_ubuntu_package_named_sha256sum(self):
        (self.bin / "sha256sum").unlink()
        (self.root / "os-release").write_text("ID=ubuntu\n")
        result = self.run_script()
        output = self.text(result)
        self.assertEqual(result.returncode, 1)
        self.assertIn("sha256sum fehlt. Auf Ubuntu: sudo apt install coreutils", output)

    def test_an_address_that_cannot_be_found_asks_for_origin(self):
        result = self.run_script(extra={"FIXTURE_NO_ROUTE": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--origin", self.text(result))
        self.assertNotIn("lumen install", "\n".join(self.calls()))
        result = self.run_script("--origin", "https://192.0.2.20", extra={"FIXTURE_NO_ROUTE": "1"}, docker=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("https://192.0.2.20/#setup=0123abcd", self.text(result))

    def test_a_failed_setup_keeps_the_data_and_says_how_to_go_on(self):
        result = self.run_script(extra={"FIXTURE_INSTALL_FAIL": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("denselben Befehl noch einmal", self.text(result))
        self.assertNotIn("Lumen läuft", self.text(result))
        self.assertNotIn("updates start", "\n".join(self.calls()))

    def test_a_failing_update_service_does_not_hide_the_working_lumen(self):
        self.stub("sudo", SUDO)
        result = self.run_script(extra={"FIXTURE_UPDATES_FAIL": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        output = self.text(result)
        self.assertIn("1. Öffne diese Adresse im Browser:\n   " + LINK, output)
        self.assertIn("Update-Dienst ließ sich nicht einschalten", output)
        self.assertIn(f"sudo {self.directory}/lumen updates start", output)

    def test_a_foreign_folder_is_not_written_into_but_an_earlier_installation_is_updated(self):
        self.directory.mkdir()
        (self.directory / "mine.txt").write_text("not Lumen")
        result = self.run_script(docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("keine Lumen-Installation", self.text(result))
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), ["mine.txt"])
        (self.directory / "mine.txt").unlink()
        self.assertEqual(self.run_script(docker=True).returncode, 0)
        self.assertEqual(self.run_script(docker=True).returncode, 0, "the same command a second time")

    def test_a_repeated_call_names_the_sign_in_and_keeps_the_link_for_an_account_that_is_still_missing(self):
        # The setup link is no use once the first account exists (the page then asks for the sign-in), and install.sh cannot tell.
        self.assertIn("1. Öffne diese Adresse im Browser:\n   " + LINK, self.text(self.run_script(docker=True)))
        for language, own_domain, certificate_of_its_own in (
            (GERMAN, "Lumen läuft. Anmelden: https://10.9.8.7\nNoch kein Konto angelegt? Dann hier einrichten: " + LINK,
             "1. Öffne diese Adresse im Browser:\n   https://10.9.8.7\n   Noch kein Konto angelegt? Dann stattdessen diese:\n   " + LINK),
            (ENGLISH, "Lumen is running. Sign in here: https://10.9.8.7\nNo account yet? Then set it up here: " + LINK,
             "1. Open this address in your browser:\n   https://10.9.8.7\n   No account yet? Then open this one instead:\n   " + LINK)):
            for options, expected in (((), certificate_of_its_own), (("--email", "me@example.org"), own_domain)):
                result = self.run_script(*options, docker=True, language=language)
                output = self.text(result, "de" if language == GERMAN else "en")
                self.assertEqual(result.returncode, 0, output)
                self.assertIn(expected, output)

    def test_the_command_in_english_on_a_system_that_is_not_german(self):
        self.stub("sudo", SUDO)
        result = self.run_script(language=ENGLISH)
        output = self.text(result, "en")
        self.assertEqual(result.returncode, 0, output)
        self.assertEqual(output.split("\n\n")[-1].splitlines(), [
            "Lumen is running. Next steps:",
            "1. Open this address in your browser:",
            "   " + LINK,
            '2. The browser warns because Lumen issues its certificate itself. Click "Advanced" and then "Proceed".',
            '3. On the page, choose English at the top and click "Set up this device". After that the warning is gone.',
            "Fingerprint of the certificate (SHA-256), to compare:",
            FINGERPRINT,
            "The link is meant for you only.",
            RESERVE_IP["en"] % "10.9.8.7",
            f"Manage: sudo {self.directory}/lumen status | logs | stop | start"])
        for sentence in ("Lumen: Downloading the checked installation package …", "Lumen: Installing Docker from the package sources of this system …",
                         "Lumen: Setup is running (https://10.9.8.7) …", "Lumen: Turning on the update service …"):
            self.assertIn(sentence, output)

    def test_the_failures_in_english(self):
        def failing(sentence, *arguments, **options):
            (self.root / "docker-installed").unlink(missing_ok=True)
            result = self.run_script(*arguments, language=ENGLISH, **options)
            self.assertEqual(result.returncode, 1, sentence)
            self.assertIn(sentence, self.text(result, "en"))

        failing("Lumen: Administrator rights are needed", extra={"FIXTURE_UID": "1000"})
        self.publish(package(), sums="0" * 64 + "  lumen-server-0123456789ab.tar.gz\n")
        failing("The checksum of the package does not match. Nothing was installed")
        self.publish(package(), sums="not a sum\n")
        failing("SHA256SUMS is invalid. Nothing was installed.")
        self.publish(package())
        failing("Docker could not be installed", extra={"FIXTURE_APT_FAIL": "1"})
        failing("The network address of this server could not be detected", extra={"FIXTURE_NO_ROUTE": "1"}, docker=True)
        failing("The setup was aborted. The message above gives the reason; your data is kept.", extra={"FIXTURE_INSTALL_FAIL": "1"}, docker=True)
        failing("The update service could not be turned on (message above)", extra={"FIXTURE_UPDATES_FAIL": "1"}, docker=True)
        (self.bin / "apt-get").unlink()
        failing("no apt-get")
        shutil.rmtree(self.release)
        failing("SHA256SUMS could not be downloaded. Check the internet connection")
        for arguments, hint in ((["--nope"], "Unknown option: --nope (help: --help)"), (["--origin"], "The value for --origin is missing"),
                                (["--package-url", "http://example.test/x"], "https:// or file://"), (["--directory", "relative"], "absolute path")):
            result = subprocess.run(["bash", str(INSTALL), *arguments], env={"PATH": str(self.bin), "LANG": ENGLISH}, capture_output=True)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertIn(hint, self.text(result, "en"), arguments)

    def test_wrong_arguments_are_refused_with_a_hint(self):
        for arguments, hint in ((["--nope"], "Unbekannte Option"), (["--origin"], "Wert für --origin fehlt"),
                                (["--package-url", "http://example.test/x"], "https:// oder file://"),
                                (["--directory", "relative"], "absoluten Pfad")):
            result = subprocess.run(["bash", str(INSTALL), *arguments], env={"PATH": str(self.bin), "LANG": GERMAN}, capture_output=True)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertIn(hint, result.stderr.decode(), arguments)
        helped = subprocess.run(["bash", str(INSTALL), "--help"], env={"PATH": str(self.bin), "LANG": GERMAN}, capture_output=True)
        self.assertEqual(helped.returncode, 0)
        self.assertIn("--origin", helped.stdout.decode())
        self.assertIn("Linux x86_64", helped.stdout.decode())

    def test_the_address_of_the_package_is_written_once_and_the_readme_names_the_same_command(self):
        text = INSTALL.read_text()
        self.assertEqual([line for line in text.splitlines() if line.startswith("package_url=")].__len__(), 1)
        command = next(line for line in text.splitlines() if line.startswith("#   wget -nv -O- "))[4:]
        self.assertIn(command, (ROOT / "README.md").read_text())
        # One repository holds this script (root of `main`) and the package (its latest release): one name, written in these places.
        repository = re.search(r"^package_url=https://github\.com/([^/]+/[^/]+)/releases/", text, re.M)[1]
        self.assertEqual(repository, "ativaro/lumen-server")
        self.assertIn(f"https://raw.githubusercontent.com/{repository}/main/install.sh", command)
        self.assertNotIn("ativaro/lumen-install", text + (ROOT / "README.md").read_text())
        for gone in ("--auth-file", "Forgejo", "git.", "read -r"):
            self.assertNotIn(gone, text)

    def test_the_installation_guides_match_the_messages_before_the_command(self):
        # The public tree replaces the German introduction with an English summary linking to the full guide.
        readme = (ROOT / "README.md").read_text().split("wget -nv", 1)[0]
        for requirement in (f"{RAM_GB} GB", "6.12", "SSE4.2"):
            self.assertIn(requirement, readme)
        guides = [("en", ROOT / "docs/README.md")]
        if "### Install with one command" in readme:
            self.assertIn("](docs/README.md)", readme)
        else:
            guides.append(("de", ROOT / "README.md"))
        for lang, path in guides:
            with self.subTest(lang=lang):
                document = " ".join(path.read_text().replace("`", "").split())
                guide = document.split("wget -nv", 1)[0].casefold()
                self.assertIn("docker-compose-plugin", guide)
                self.assertIn(render(merged("install.sh")[lang]["root_command"], "/srv/lumen") + " status", document)
                # Without AVX2 not only long recordings reach their bound in time: the guides name what can.
                for word in {"de": ("Vorlesen", "Diktat", "Sprachnachrichten", "Mitschrift"),
                             "en": ("reading aloud", "dictation", "voice messages", "meeting transcripts")}[lang]:
                    self.assertIn(word.casefold(), guide, word)
                messages = merged("lumen")[lang]
                for key in ("linux_only", "kernel_ubuntu", "kernel_debian", "wsl", "low_memory", "reserve_ip"):
                    sentence = render(messages[key], "192.168.1.20" if key == "reserve_ip" else str(RAM_GB))
                    self.assertIn(sentence.casefold(), guide, key)
        for lang in ("de", "en"):
            self.assertEqual(merged("install.sh")[lang]["reserve_ip"], merged("lumen")[lang]["reserve_ip"])

    def test_the_update_guide_names_the_data_folder_of_the_standard_installation(self):
        # install.sh runs the package from its folder without --directory, so the data folder is `instance` in there. It is the
        # only folder of Lumen that the update service has inside its container.
        standard = re.search(r"^directory=(\S+)$", INSTALL.read_text(), re.M)[1]
        name = re.search(r"^name=(\S+)$", LAUNCHER.read_text(), re.M)[1]
        self.assertIn('directory="$package/instance"', UPDATES.read_text())
        guide = " ".join((ROOT / "docs/server-updates.md").read_text().replace("\\\n", " ").split())
        self.assertEqual(set(re.findall(rf"--directory ({standard}[\w/]*)", guide)), {f"{standard}/instance"})
        self.assertIn(f"`sudo {standard}/lumen updates start --directory {standard}/instance`", guide)
        self.assertIn(f"sudo docker exec {name}-updater restic --no-cache -r {standard}/instance/updater/backups"
                      f" -p {standard}/instance/updater/backup.key check --read-data", guide)

    def test_packaged_instructions_link_to_the_public_installation_guide(self):
        readme = (ROOT / "deploy/container/README.md").read_text()
        self.assertIn("https://github.com/ativaro/lumen-server/blob/main/docs/README.md#install-with-one-command", readme)
        self.assertNotIn("../../docs/README.md", readme)

    def test_the_old_private_way_is_gone_from_the_documents(self):
        self.assertFalse((ROOT / "docs/private-install.md").exists())
        self.assertFalse((ROOT / "tests/test_private_installer.py").exists())
        for path in ROOT.rglob("*.md"):
            relative = path.relative_to(ROOT)
            if relative.parts[0] in ("node_modules", "licenses", "web", "desktop", "tasks") or str(relative) == "PUBLICATION.md":
                continue
            text = path.read_text(errors="replace")
            for gone in ("private-install", "--from-source", "privater Einzeiler", "private installer", "privaten Installationsstart"):
                self.assertNotIn(gone, text, f"{relative}: {gone}")


class MachineCheckTests(unittest.TestCase):
    """`./lumen check` before Docker exists: the same rules and sentences as `install`."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lumen-check-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("sh", "dirname", "cat", "sed"):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "uname").write_text('#!/bin/sh\ncase "$1" in -s) echo "$FIXTURE_SYSTEM";; -m) echo "$FIXTURE_ARCH";; -r) echo "$FIXTURE_KERNEL";; esac\n')
        (self.bin / "nproc").write_text('#!/bin/sh\necho "$FIXTURE_CORES"\n')
        (self.bin / "grep").write_text('#!/bin/sh\n[ "$*" = "-qw sse4_2 /proc/cpuinfo" ] && [ -n "$FIXTURE_NO_SSE42" ] && exit 1\n[ "$*" = "-qw avx2 /proc/cpuinfo" ] && [ -n "$FIXTURE_NO_AVX2" ] && exit 1\nexit 0\n')
        for name in ("uname", "nproc", "grep"):
            (self.bin / name).chmod(0o755)
        self.package = self.root / "package"
        self.package.mkdir()
        (self.package / "lumen").write_text(with_machine_files(LAUNCHER, self.root))

    def check(self, arch="x86_64", cores="2", kernel="6.12.0", sse42=True, avx2=True, language=GERMAN, system="Linux"):
        env = {"PATH": str(self.bin), "HOME": str(self.root), "LANG": language, "FIXTURE_ARCH": arch, "FIXTURE_CORES": cores,
               "FIXTURE_KERNEL": kernel, "FIXTURE_NO_SSE42": "" if sse42 else "1",
               "FIXTURE_NO_AVX2": "" if avx2 else "1", "FIXTURE_SYSTEM": system}
        result = subprocess.run(["sh", str(self.package / "lumen"), "check"], env=env, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def space(self, *, docker=False, sizes=True, **fixtures):
        """`./lumen check` of a package that names its download sizes, with a stand-in `df`."""
        (self.bin / "df").write_text(DF)
        (self.bin / "df").chmod(0o755)
        if docker:
            (self.bin / "docker").write_text("#!/bin/sh\nexit 0\n")
            (self.bin / "docker").chmod(0o755)
        if sizes:
            (self.package / "download-sizes").write_bytes(download_sizes())
        env = {"PATH": str(self.bin), "HOME": str(self.root), "LANG": GERMAN, "FIXTURE_ARCH": "x86_64", "FIXTURE_CORES": "2",
               "FIXTURE_KERNEL": "6.12.0", "FIXTURE_SYSTEM": "Linux", "FIXTURE_NO_SSE42": "", "FIXTURE_NO_AVX2": "",
               **{name: str(value) for name, value in fixtures.items()}}
        result = subprocess.run(["sh", str(self.package / "lumen"), "check"], env=env, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def test_the_package_says_what_it_loads_and_opencode_with_it(self):
        lines = download_sizes().decode().splitlines()
        self.assertEqual(len(lines), len(IMAGE_BYTES) + 1)
        self.assertEqual(lines[0], f"registry.test/api@sha256:{'a' * 64} {IMAGE_BYTES['api'] * 3 // 4} {IMAGE_BYTES['api']}")
        pinned = json.loads((ROOT / "deploy/engine/upstream.json").read_text())["release"]
        program = pinned['archive_bytes'] + pinned['binary_bytes']
        self.assertEqual(lines[-1], f"engine {program} {program}")
        # Where no image of it is on the machine that makes the package, there is no file rather than a wrong one.
        images = {role: f"registry.test/{role}@sha256:{'a' * 64}" for role in IMAGE_BYTES}
        self.assertEqual(release_tool().download_sizes(images, measure=lambda ref: None), b"")

    def test_too_little_space_is_said_before_docker_is_installed_with_what_is_missing_and_where(self):
        # Before Docker is there, its kind of store is open: the smaller size counts. 6 GB of images, 3 GiB free.
        code, output = self.space(FIXTURE_FREE=3 * GIB)
        self.assertEqual(code, 1, output)
        self.assertEqual(output.strip(), "Lumen: " + render(table(LAUNCHER)["de"]["no_room"], "3", "/var/lib/docker"))
        # OpenCode goes into the data folder: on a disk of its own that one is looked at too.
        code, output = self.space(FIXTURE_DATA_FREE=100_000)
        self.assertEqual(code, 1, output)
        self.assertIn(str(self.package / "instance"), output)
        # On one disk both have to fit together.
        self.assertEqual(self.space(FIXTURE_FREE=6_000_000)[0], 0)
        self.assertEqual(self.space(FIXTURE_FREE=6_000_000, FIXTURE_ONE_DISK="1")[0], 1)

    def test_enough_space_or_none_to_be_found_out_says_nothing(self):
        for case in (dict(), dict(FIXTURE_NO_DF="1"), dict(FIXTURE_FREE=1, sizes=False),
                     # With Docker here, `install` looks: it knows which images are here already.
                     dict(FIXTURE_FREE=1, docker=True)):
            with self.subTest(case=case):
                (self.package / "download-sizes").unlink(missing_ok=True)
                self.assertEqual(self.space(**case), (0, ""))
                (self.bin / "docker").unlink(missing_ok=True)

    def test_a_machine_that_meets_every_rule_passes_in_silence(self):
        for kernel in ("6.12.0", "6.17.0-1-generic", "7.0.1", "10.1"):
            self.assertEqual(self.check(kernel=kernel), (0, ""), kernel)
        self.assertEqual(self.check(arch="amd64", cores="64"), (0, ""))

    def test_low_total_memory_warns_without_stopping_at_the_documented_boundary(self):
        # Linux reports KiB, the installation guide uses decimal GB. Free memory is not the total.
        threshold = RAM_GB * 10**9 // 1024
        for lang, locale, phrase in (("de", GERMAN, f"{RAM_GB} GB Arbeitsspeicher"), ("en", ENGLISH, f"{RAM_GB} GB of RAM")):
            with self.subTest(lang=lang):
                for total in (threshold - 1, threshold, threshold * 2, "unknown"):
                    (self.root / "meminfo").write_text(f"MemTotal:       {total} kB\nMemFree: 128 kB\n")
                    code, output = self.check(language=locale)
                    self.assertEqual(code, 0, output)
                    if total == threshold - 1:
                        self.assertIn(phrase, output)
                        self.assertEqual(foreign("lumen", output, lang), [])
                    else:
                        self.assertEqual(output, "", total)

    def test_without_avx2_the_slow_speech_recognition_is_named_and_setup_still_allowed(self):
        # A virtual machine often has SSE4.2 without AVX2 although its host has it: one setting changes that.
        for lang, locale, setting in (("de", GERMAN, "„host“"), ("en", ENGLISH, '"host"')):
            with self.subTest(lang=lang):
                code, output = self.check(avx2=False, language=locale)
                self.assertEqual(code, 0, output)
                self.assertIn("AVX2", output)
                self.assertIn(setting, output)
                self.assertEqual(foreign("lumen", output, lang), [])

    def test_wsl2_warns_about_other_devices_and_still_allows_setup(self):
        for lang, locale, phrase in (("de", GERMAN, "andere Geräte"), ("en", ENGLISH, "other devices")):
            for kernel in ("6.18.0-microsoft-standard-WSL2", "6.12.0-microsoft-standard"):
                with self.subTest(lang=lang, kernel=kernel):
                    code, output = self.check(kernel=kernel, language=locale)
                    self.assertEqual(code, 0, output)
                    self.assertIn("WSL2", output)
                    self.assertIn(phrase, output)
                    self.assertEqual(foreign("lumen", output, lang), [])

    def test_old_wsl2_kernel_is_not_the_ubuntu_kernel(self):
        (self.root / "os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        code, output = self.check(kernel="5.15.0-microsoft-standard-WSL2")
        self.assertEqual(code, 1)
        self.assertIn("Linux 6.12", output)
        self.assertNotIn("apt install", output)
        self.assertIn("andere Geräte", output)

    def test_each_failing_rule_explains_what_to_do(self):
        for arguments, sentence in (
            ({"sse42": False}, "sonst einen neueren Rechner verwenden. Danach denselben Befehl noch einmal."),
            ({"kernel": "6.8.0-45-generic"}, "Linux-Kern dieses Rechners (6.8.0-45-generic) ist zu alt"),
            ({"kernel": "5.15.0"}, "Ubuntu Server 26.04 LTS"),
            ({"arch": "aarch64"}, "Intel- oder AMD-Prozessor (x86_64). ARM geht noch nicht."),
        ):
            with self.subTest(arguments=arguments):
                code, text = self.check(**arguments)
                self.assertEqual(code, 1, arguments)
                self.assertIn(sentence, text)
                self.assertTrue(text.startswith("Lumen: ") and text.count("\n") == 1, text)

    def test_the_first_failing_rule_is_the_one_reported(self):
        self.assertIn("SSE4.2", self.check(cores="1", sse42=False, kernel="5.4.0")[1])
        self.assertIn("SSE4.2", self.check(sse42=False, kernel="5.4.0")[1])

    def test_non_linux_hosts_need_a_linux_server(self):
        for system in ("Darwin", "MSYS_NT-10.0"):
            for locale in (GERMAN, ENGLISH):
                with self.subTest(system=system, locale=locale):
                    code, output = self.check(system=system, language=locale)
                    self.assertEqual(code, 1)
                    for word in ("Windows", "macOS", "Lumen läuft nur auf Linux." if locale == GERMAN else "Lumen runs on Linux only."):
                        self.assertIn(word, output)

    def test_old_kernel_names_the_way_forward_only_for_the_matching_system(self):
        for release, remedy in (
            ('VERSION_ID="24.04"\nID=ubuntu', "sudo apt install linux-generic-hwe-24.04"),
            ("ID='debian'\nVERSION_ID=12", "linux-image-amd64"),
            ("ID=arch", "linux"),
            ("ID=cachyos", "linux-cachyos"),
            ('ID=other\nID_LIKE=ubuntu\nVERSION_ID="24.04"', "Ubuntu Server 26.04 LTS"),
            ('ID=ubuntu\nVERSION_ID="22.04"', "Ubuntu Server 26.04 LTS"),
            ('ID=debian\nVERSION_ID="13"', "Ubuntu Server 26.04 LTS"),
        ):
            (self.root / "os-release").write_text(release + f'\nOTHER=$(: > {self.root}/executed)\n')
            for lang, locale, restart in (("de", GERMAN, "neu starten"), ("en", ENGLISH, "reboot")):
                with self.subTest(release=release, lang=lang):
                    code, output = self.check(kernel="6.1.0-test", language=locale)
                    self.assertEqual(code, 1)
                    self.assertEqual(output.count("\n"), 1, output)
                    self.assertIn("6.1.0-test", output)
                    self.assertIn("Linux 6.12", output)
                    self.assertIn(remedy, output)
                    self.assertNotIn(" – ", output)
                    self.assertEqual("sudo apt" in output, remedy.startswith("sudo apt"), output)
                    self.assertEqual("bookworm-backports" in output, remedy == "linux-image-amd64", output)
                    if remedy != "Ubuntu Server 26.04 LTS":
                        self.assertIn(restart, output)
                    self.assertEqual(foreign("lumen", output, lang), [], output)
                    self.assertFalse((self.root / "executed").exists())

    def test_the_same_sentences_in_english_for_a_system_that_is_not_german(self):
        for arguments, sentence in (
            ({"sse42": False}, "The processor lacks SSE4.2"),
            ({"kernel": "6.8.0-45-generic"}, "The Linux kernel of this computer (6.8.0-45-generic) is too old"),
            ({"kernel": "5.15.0"}, "Ubuntu Server 26.04 LTS"),
            ({"arch": "aarch64"}, "x86_64"),
        ):
            for language in (ENGLISH, "en_US.UTF-8", ""):
                with self.subTest(arguments=arguments, language=language):
                    code, text = self.check(language=language, **arguments)
                    self.assertEqual(code, 1, arguments)
                    self.assertIn(sentence, text)
                    self.assertTrue(text.startswith("Lumen: ") and text.count("\n") == 1, text)
                    self.assertEqual(foreign("lumen", text, "en"), [], text)
                    self.assertNotIn(" – ", text)

    def test_any_processor_count_passes(self):
        for cores in ("1", "2", "4", "32"):
            self.assertEqual(self.check(cores=cores), (0, ""), cores)


class PackageHintTests(unittest.TestCase):
    """What the launcher of the installed package prints names `sudo /srv/lumen/lumen`, as install.sh does: the folder is for the
    administrator only, so the `./lumen` of the source tree does not work there. Docker is a stand-in that answers like a healthy one."""

    DOCKER = r"""#!/bin/sh
case "$*" in
 "compose version"*|info|"image inspect "*|"network ls "*|"network inspect "*|"ps -aq "*) ;;
 "context inspect "*) echo unix:///var/run/docker.sock;;
 "info --format {{json .SecurityOptions}}") echo '["name=seccomp"]';;
 "info --format {{.Architecture}}") echo x86_64;;
 "info --format {{.NCPU}}") echo 4;;
 "info --format {{.KernelVersion}}") echo 6.17.0-1-generic;;
 *"container-install prepare "*)
  while [ "$#" -gt 0 ]; do
   case "$1" in --host-dir) folder=$2;; --origin) origin=${2%/};; esac
   shift
  done
  printf '%s\n' "$origin" > @STATE@/origin
  printf 'LUMEN_TLS="internal"\nLUMEN_ORIGIN="%s"\n' "$origin" > "$folder/.env";;
 *"container-install info --field name") echo lumen-server;;
 *"container-install info --field origin") cat @STATE@/origin;;
 *"container-install link") echo "$(cat @STATE@/origin)/#setup=0123abcd";;
 *"container-install probe "*) [ ! -e @STATE@/probe-fails ];;
 *"container-install "*) ;;
 *" ps -q web") [ -e @STATE@/no-web ] || echo web123;;
 *" exec -T web cat "*) cat @STATE@/root.crt;;
 *" exec -T "*) echo 1;;
 *" up -d "*) [ ! -e @STATE@/up-fails ];;
 "run --rm --network none --read-only -v "*" name "*) echo lumen-server;;
 "inspect --format {{.State.Status}} {{.Config.Image}} lumen-server-updater") echo "exited image";;
esac
"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="lumen-hint-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(os.path.realpath(temporary.name))
        self.bin, self.state, self.package, self.data = (self.root / name for name in ("bin", "state", "package", "data"))
        for folder in (self.bin, self.state, self.package, self.data, self.root / "home"):
            folder.mkdir()
        for name in ("sh", "env", "dirname", "cat", "mkdir", "cp", "mv", "rm", "id", "uname", "sed", "base64", "sha256sum", "tr"):
            (self.bin / name).symlink_to(shutil.which(name))
        stubs = {"docker": self.DOCKER.replace("@STATE@", str(self.state)), "flock": "#!/bin/sh\nexit 1\n",
                 "grep": f'#!/bin/sh\ncase "$*" in "-qw sse4_2 /proc/cpuinfo"|"-qw avx2 /proc/cpuinfo") exit 0;; esac\nexec {shutil.which("grep")} "$@"\n'}
        for name, body in stubs.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        (self.package / "lumen").write_text(with_machine_files(LAUNCHER, self.root))
        shutil.copy(UPDATES, self.package / "updates")
        (self.package / "images.env").write_text(TEST_IMAGES)
        (self.package / "updater.image").write_text("registry.test/updater@sha256:" + "b" * 64 + "\n")
        (self.package / "compose.yaml").touch()
        (self.state / "origin").write_text("https://localhost:18443")
        (self.state / "root.crt").write_text(PEM)
        self.instance = self.package / "instance"
        self.command = f"sudo {self.package}/lumen"

    def run_launcher(self, launcher, *arguments, language=ENGLISH, **env):
        env = {"PATH": str(self.bin), "HOME": str(self.root / "home"), "XDG_DATA_HOME": str(self.data), "LANG": language, **env}
        result = subprocess.run(["sh", str(launcher), *arguments], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return result.returncode, result.stdout + result.stderr

    def hint(self, key, *arguments, files=(), values=(), program="lumen", code=1):
        """Runs the launcher of the package in both languages: it must print message `key` with the sudo command, and no ./lumen."""
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for language, locale in (("en", ENGLISH), ("de", GERMAN)):
            result, output = self.run_launcher(self.package / "lumen", *arguments, language=locale)
            self.assertEqual(result, code, output)
            self.assertIn(render(merged(program)[language][key], self.command, *values), output)
            self.assertNotIn("./lumen", output)

    def test_no_message_names_the_command_of_the_source_tree_except_the_one_that_is_about_the_source_tree(self):
        for program, allowed in (("install.sh", []), ("lumen", ["images_missing"]), ("updates", [])):
            for language, messages in merged(program).items():
                self.assertEqual(sorted(key for key, fmt in messages.items() if "./lumen" in fmt), allowed, f"{program} {language}")

    def test_what_the_update_service_and_the_web_page_show_names_the_command_of_the_package_too(self):
        # The service and the page do not know the folder of the package: they name the standard one.
        shown = [(path.name, line.strip()[:60]) for path in (*(ROOT / "web/src").glob("*.ts*"), ROOT / "web/src/en.json", *(ROOT / "updater/src").glob("*.rs"))
                 for line in path.read_text().splitlines() if re.search(r"\./lumen [a-z]", line) and not line.lstrip().startswith("//")]
        self.assertEqual(shown, [])
        self.assertIn("sudo /srv/lumen/lumen updates configure", (ROOT / "updater/src/runtime.rs").read_text())
        self.assertIn("sudo /srv/lumen/lumen updates start", (ROOT / "web/src/update-setup.tsx").read_text())

    def install_with_little_space(self, *, free=GIB, present=(), driver="", **env):
        """A first `./lumen install` of a package that names its download sizes; the images in `present` are here already."""
        docker = self.bin / "docker"
        if not (self.state / "calls").exists():
            (self.bin / "df").write_text(DF)
            (self.bin / "df").chmod(0o755)
            (self.bin / "touch").symlink_to(shutil.which("touch"))
            body = docker.read_text().replace("#!/bin/sh\n", "#!/bin/sh\n" + rf"""printf '%s\n' "$*" >> {self.state}/calls
case "$*" in
 "info --format {{{{.DockerRootDir}}}}") echo {self.root}/docker-store; exit;;
 "info --format {{{{json .DriverStatus}}}}") cat {self.state}/driver 2>/dev/null; exit;;
 "image inspect "*) grep -qxF "$3" {self.state}/present 2>/dev/null; exit;;
esac
""", 1)
            docker.write_text(body)
        (self.state / "calls").write_text("")
        (self.state / "present").write_text("".join(f"registry.test/{role}@sha256:{'a' * 64}\n" for role in present))
        (self.state / "driver").write_text(driver)
        (self.package / "download-sizes").write_bytes(download_sizes())
        code, output = self.run_launcher(self.package / "lumen", "install", FIXTURE_FREE=str(free), **env)
        return code, output, (self.state / "calls").read_text().splitlines()

    def test_install_says_too_little_space_before_it_loads_anything(self):
        code, output, calls = self.install_with_little_space()
        self.assertEqual(code, 1, output)
        self.assertEqual(output.strip(), "Lumen: " + render(table(LAUNCHER)["en"]["no_room"], "5", f"{self.root}/docker-store"))
        self.assertFalse([c for c in calls if c.startswith("pull") or " pull" in c or " up " in c], calls)
        # What is here already needs no room: 4 GiB do not hold 6 GB, but what is left beside the API image.
        self.assertEqual(self.install_with_little_space(free=4 * GIB)[0], 1)
        self.assertEqual(self.install_with_little_space(free=4 * GIB, present=("api",))[0], 0)

    def test_install_never_holds_back_what_loads_nothing_or_cannot_be_counted(self):
        everything = tuple(IMAGE_BYTES)
        self.assertEqual(self.install_with_little_space(free=1, present=everything)[:1], (0,))
        shutil.rmtree(self.instance)
        # A download that broke off left parts that cannot be counted.
        (self.package / ".download-started").touch()
        self.assertEqual(self.install_with_little_space(free=1)[:1], (0,))
        self.assertFalse((self.package / ".download-started").exists())
        # An installation that exists is updated or repaired: its images and partial layers are not for this check.
        self.assertEqual(self.install_with_little_space(free=1)[:1], (0,))

    def test_with_containerds_store_the_images_are_looked_for_where_containerd_keeps_them(self):
        store = self.root / "containerd-store"
        store.mkdir()
        (self.root / "containerd.toml").write_text(f"#root = '/var/lib/containerd'\nroot = '{store}'\n")
        # 7 GiB hold the 6 GB of Docker's own store, not the 8 GB containerd's takes.
        self.assertEqual(self.install_with_little_space(free=7 * GIB)[0], 0)
        shutil.rmtree(self.instance)
        code, output, _ = self.install_with_little_space(free=7 * GIB, driver='[["driver-type","io.containerd.snapshotter.v1"]]')
        self.assertEqual(code, 1, output)
        self.assertIn(str(store), output)

    def test_an_unknown_command_names_the_help_of_the_package(self):
        self.hint("unknown_command", "nope")

    def test_install_checks_the_kernel_docker_reports_before_loading_images(self):
        (self.root / "os-release").write_text('ID=debian\nVERSION_ID="12"\n')
        docker = self.bin / "docker"
        docker.write_text(docker.read_text().replace("6.17.0-1-generic", "6.1.0-amd64"))
        code, output = self.run_launcher(self.package / "lumen", "install")
        self.assertEqual(code, 1)
        self.assertIn("6.1.0-amd64", output)
        self.assertIn("bookworm-backports", output)
        self.assertFalse(self.instance.exists())

    def test_manual_install_warns_once_and_the_one_command_install_already_warned_at_check(self):
        (self.root / "meminfo").write_text("MemTotal: 2097152 kB\n")
        docker = self.bin / "docker"
        docker.write_text(docker.read_text().replace("6.17.0-1-generic", "6.18.0-microsoft-standard-WSL2"))
        for flag, expected in (("", 1), ("1", 0)):
            code, output = self.run_launcher(self.package / "lumen", "install", LUMEN_INSTALL_SH=flag)
            self.assertEqual(code, 0, output)
            self.assertIn("Lumen Server is ready", output)
            for warning in (f"{RAM_GB} GB of RAM", "WSL2"):
                self.assertEqual(output.count(warning), expected, output)
                if expected:
                    self.assertLess(output.index(warning), output.index("1/2"))

    def test_manual_install_reserves_only_a_network_ip_before_preparing_and_after_the_link(self):
        for i, origin in enumerate(("https://192.0.2.8:9443", "https://lumen.example.org", "https://127.0.0.1:9443")):
            code, output = self.run_launcher(self.package / "lumen", "install", "--origin", origin, "--directory", str(self.data / str(i)))
            self.assertEqual(code, 0, output)
            if "192.0.2.8" in origin:
                hint = RESERVE_IP["en"] % "192.0.2.8"
                self.assertEqual(output.count(hint), 2, output)
                self.assertLess(output.index(hint), output.index("1/2"))
                self.assertGreater(output.rindex(hint), output.index("#setup"))
            else:
                self.assertNotIn("router", output)

    def test_existing_package_never_recommends_the_rejected_address(self):
        self.instance.mkdir()
        (self.instance / ".env").write_text('LUMEN_ORIGIN="https://192.0.2.10"\n')
        (self.state / "origin").write_text("https://192.0.2.10")
        code, output = self.run_launcher(self.package / "lumen", "install", "--origin", "https://192.0.2.20")
        self.assertEqual(code, 1, output)
        self.assertIn("without --origin", output)
        self.assertNotIn("192.0.2.20", output)

    def test_manual_install_recalls_the_saved_address_before_setup(self):
        self.instance.mkdir()
        (self.instance / ".env").write_text('LUMEN_ORIGIN="https://192.0.2.10"\n')
        (self.state / "origin").write_text("https://192.0.2.10")
        code, output = self.run_launcher(self.package / "lumen", "install")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count(RESERVE_IP["en"] % "192.0.2.10"), 2, output)

    def test_missing_docker_or_compose_on_arch_names_the_local_packages(self):
        (self.root / "os-release").write_text("ID=arch\n")
        docker = self.bin / "docker"
        docker.write_text("#!/bin/sh\nexit 1\n")
        for missing in ("compose", "docker"):
            if missing == "docker":
                docker.unlink()
            with self.subTest(missing=missing):
                code, output = self.run_launcher(self.package / "lumen", "install")
                self.assertEqual(code, 1)
                self.assertIn("docker and docker-compose", output)
                self.assertNotIn("apt install", output)

    def test_missing_docker_and_missing_compose_have_distinct_remedies(self):
        docker = self.bin / "docker"
        docker.write_text("#!/bin/sh\nexit 1\n")
        for package, expected in (("Docker Compose", "docker-compose-v2 (bei Docker"), ("Docker", "docker.io docker-compose-v2 docker-buildx")):
            if package == "Docker":
                docker.unlink()
            for system, version, remedy in (("ubuntu", "24.04", expected), ("debian", "12", "docker-compose-plugin"),
                                            ("debian", "13", "docker.io und docker-compose")):
                (self.root / "os-release").write_text(f'ID={system}\nVERSION_ID="{version}"\n')
                with self.subTest(package=package, system=system, version=version):
                    code, output = self.run_launcher(self.package / "lumen", "install", language=GERMAN)
                    self.assertEqual(code, 1)
                    self.assertIn(f"Lumen: {package} fehlt.", output)
                    self.assertIn(remedy, output)
                    self.assertIn("Danach denselben Befehl noch einmal.", output)

    def test_install_by_hand_ends_with_the_steps_in_the_browser_only_where_lumen_issued_the_certificate(self):
        self.instance.mkdir()
        link = "https://localhost:18443/#setup=0123abcd"
        for language, locale in (("en", ENGLISH), ("de", GERMAN)):
            messages = merged("lumen")[language]
            steps, fingerprint = render(messages["certificate_steps"], link), render(messages["certificate_fingerprint"], FINGERPRINT)
            (self.instance / ".env").write_text('LUMEN_TLS="internal"\n')
            code, output = self.run_launcher(self.package / "lumen", "install", language=locale)
            self.assertEqual(code, 0, output)
            self.assertTrue(output.endswith(steps + "\n" + fingerprint + "\n"), output)
            self.assertNotIn("certificate --directory", output)
            # The published images come without OpenCode: both ways of installing say that it is still on its way.
            self.assertIn(messages["engine_loading"], output)
            # Called by install.sh, which says all of this once at its own end.
            code, output = self.run_launcher(self.package / "lumen", "install", language=locale, LUMEN_INSTALL_SH="1")
            self.assertEqual(code, 0, output)
            self.assertNotIn(link, output)
            self.assertNotIn(FINGERPRINT, output)
            self.assertIn(messages["engine_loading"], output)
            # With a public certificate there is only the link.
            (self.instance / ".env").write_text('LUMEN_TLS="me@example.org"\n')
            code, output = self.run_launcher(self.package / "lumen", "install", language=locale)
            self.assertEqual(code, 0, output)
            self.assertTrue(output.endswith(render(messages["setup_link"], link) + "\n"), output)
            self.assertNotIn(FINGERPRINT, output)
        code, output = self.run_launcher(self.package / "lumen", "certificate")
        self.assertEqual((code, output), (0, PEM), "the command itself stays")

    def test_the_installer_and_the_web_page_use_the_same_words_and_the_page_has_english_texts(self):
        page = (ROOT / "web/src/device-setup.tsx").read_text()
        english = json.loads((ROOT / "web/src/en.json").read_text())
        used = set(re.findall(r'\btr\("((?:[^"\\]|\\.)*)"\)', page))
        self.assertEqual(sorted(used - set(english)), [])
        name = "Dieses Gerät einrichten"
        self.assertIn(name, used)
        for program, key in (("install.sh", "step_warning"), ("lumen", "certificate_steps")):
            self.assertIn(f"„{name}“", merged(program)["de"][key])
            self.assertIn(f'"{english[name]}"', merged(program)["en"][key])

    def test_a_service_that_does_not_start_or_answer_names_the_logs_of_the_package(self):
        for name, key in (("up-fails", "start_failed"), ("no-web", "web_not_running"), ("probe-fails", "web_unreachable")):
            (self.state / name).touch()
            self.hint(key, "install", values=(str(self.instance),))
            (self.state / name).unlink()

    def test_a_running_update_names_the_status_of_the_package(self):
        self.hint("maintenance", "install", files=[self.instance / "updater-api/maintenance"])
        (self.instance / "updater-api/maintenance").unlink()
        self.hint("update_running", "install", files=[self.instance / "updater-api/operation.lock"])

    def test_install_finishes_an_update_that_was_left_open(self):
        """A power cut or a full disk left the update open and the lock free: the install command starts a fresh update
        service, waits until it has finished and goes on. If that fails, it says what to do."""
        maintenance = self.instance / "updater-api/maintenance"
        (self.bin / "flock").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "sleep").symlink_to(shutil.which("true"))
        for finishes, phase in ((True, ""), (False, "recovering"), (False, "recovery_failed")):
            for path in (maintenance, self.instance / "updater-api/operation.lock", self.instance / "updater/config.json",
                         self.instance / "updater/state.json", self.instance / ".lumen-install.json", self.instance / "compose.yaml"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            (self.instance / "updater/state.json").write_text(f'{{"phase":"{phase}"}}')
            answers = f'"exec lumen-server-updater "*) {f"rm -f {maintenance}" if finishes else ":"};;\n *" spawn "*) : > {self.state}/spawned;;\n'
            (self.bin / "docker").write_text(self.DOCKER.replace("@STATE@", str(self.state)).replace('case "$*" in\n', 'case "$*" in\n ' + answers))
            code, output = self.run_launcher(self.package / "lumen", "install", LUMEN_INSTALL_SH="1")
            self.assertTrue((self.state / "spawned").exists(), output)
            self.assertIn(render(merged("updates")["en"]["finishing"]), output)
            if finishes:
                self.assertEqual(code, 0, output)
                self.assertIn("Lumen Server is ready", output)
            else:
                self.assertEqual(code, 1, output)
                # Where the service has given up, running the same command again leads nowhere.
                messages = merged("updates")["en"]
                repeat = render(messages["unfinished"], str(self.instance))
                if phase == "recovery_failed":
                    self.assertNotIn(repeat, output)
                    self.assertIn(render(messages["closed"], str(self.instance), str(self.instance), self.command, str(self.instance)), output)
                else:
                    self.assertIn(repeat, output)
                self.assertNotIn("Lumen Server is ready", output)

    def test_the_update_service_names_the_command_of_the_package_too(self):
        (self.instance / "updater-api").mkdir(parents=True)
        (self.instance / ".lumen-install.json").touch()
        self.hint("compose_missing", "updates", "start", program="updates", values=("",))
        for path in (self.instance / "compose.yaml", self.instance / "updater/config.json", self.instance / "updater-api/operation.lock"):
            path.parent.mkdir(exist_ok=True)
            path.touch()
        self.hint("update_running", "updates", "start", program="updates", values=("",))

    def test_the_update_steps_wait_and_install_takes_the_loaded_version(self):
        """No number to search for in the status, and no status command to type in between."""
        self.instance.mkdir()
        (self.instance / ".lumen-install.json").touch()
        (self.bin / "sleep").symlink_to(shutil.which("true"))
        calls, status = self.state / "calls", self.state / "status"
        # Every status call takes the next line, the last one stays; SILENT is a service that does not answer.
        answers = (f'"exec lumen-server-updater "*\'"status"\'*) read -r line < {status}; [ -z "$(sed -n 2p {status})" ] || sed -i 1d {status}\n'
                   f'  [ "$line" != SILENT ] || exit 1; echo "$line";;\n "exec lumen-server-updater "*) echo "$6" >> {calls};;\n')
        (self.bin / "docker").write_text(self.DOCKER.replace("@STATE@", str(self.state)).replace('case "$*" in\n', 'case "$*" in\n ' + answers))

        def rest(busy=False, downloaded=7, phase="complete", withheld=None, message="said by the service"):
            return json.dumps({"busy": busy, "downloaded": downloaded, "message": message, "phase": phase, "withheld": withheld},
                              ensure_ascii=False, separators=(",", ":"))

        # What the service says where it does not know the installed version; the script knows the sentence by its start.
        service = (ROOT / "updater/src/runtime.rs").read_text(encoding="utf-8")
        unknown = re.search(r'const UNKNOWN: &str = "([^"]+)', service)[1]
        # What it says after a try that did not get through; it goes on by itself and stays busy.
        retry = re.search(r'"(Noch nicht gelungen\.[^"]*)"', service)[1]

        def run(replies, *arguments):
            calls.unlink(missing_ok=True)
            status.write_text("".join(reply + "\n" for reply in replies))
            code, output = self.run_launcher(self.package / "lumen", "updates", *arguments)
            return code, output, calls.read_text().splitlines() if calls.exists() else []

        messages = merged("updates")["en"]
        running = [rest(busy=True, phase="installing"), "SILENT", rest()]

        # Nothing newer is said in one sentence, told by the version numbers of the status. The notes of a version are
        # free text, and the service writes its keys in this order.
        def at(current, candidate, **fields):
            def version(sequence):
                return sequence and {"images": {"api": "x"}, "notes": 'not "sequence":99', "sequence": sequence, "version": "1"}

            return json.dumps({**json.loads(rest(**fields)), "candidate": version(candidate), "candidate_sha256": None,
                               "current": version(current), "current_sha256": None}, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

        for language, locale in (("en", ENGLISH), ("de", GERMAN)):
            for arguments, replies, sent, key in (
                    (["check"], [at(7, 7, phase="ready")], ['{"action":"check"}'], "up_to_date"),
                    # Nothing is asked for: the service would refuse it, and the page would show a failure.
                    (["download"], [at(7, 7, phase="ready")], [], "up_to_date"),
                    (["check"], [at(7, 8, phase="ready")], ['{"action":"check"}'], "done"),
                    (["download"], [at(7, 8, phase="ready"), at(7, 8, phase="downloaded")], ['{"action":"download"}'], "done")):
                with self.subTest(arguments=arguments, replies=replies, language=language):
                    calls.unlink(missing_ok=True)
                    status.write_text("".join(reply + "\n" for reply in replies))
                    code, output = self.run_launcher(self.package / "lumen", "updates", *arguments, language=locale)
                    self.assertEqual((code, calls.read_text().splitlines() if calls.exists() else []), (0, sent), output)
                    self.assertTrue(output.endswith(render(merged("updates")[language][key]) + "\n"), output)
        # A service that does not answer the question ahead is asked to load as before: it says itself what is wrong.
        code, output, asked = run(["SILENT", rest(phase="downloaded")], "download")
        self.assertEqual((code, asked), (0, ['{"action":"download"}']), output)
        # What the last check left over is no answer to a check that failed.
        code, output, _ = run([at(7, 7, phase="failed")], "check")
        self.assertEqual(code, 1, output)
        self.assertIn(render(messages["step_failed"]), output)
        for arguments, replies, sent in (
                (["install"], [rest(phase="downloaded"), *running], '{"action":"install","sequence":7}'),
                (["install", "--sequence", "5"], running, '{"action":"install","sequence":5}'),
                (["rollback", "--sequence", "4"], running, '{"action":"rollback","sequence":4}'),
                (["check"], [rest(busy=True, phase="checking"), rest(downloaded=None, phase="ready")], '{"action":"check"}'),
                # An unknown installed version reads as failed, whatever the step did.
                (["check"], [rest(downloaded=None, phase="failed", withheld=7, message=unknown)], '{"action":"check"}'),
                (["download"], [rest(phase="failed", withheld=7, message=unknown)], '{"action":"download"}'),
                (["download"], [rest(busy=True, phase="downloading"), rest(phase="downloaded")], '{"action":"download"}'),
                # A way back that is on its way is an ordinary step.
                (["rollback", "--sequence", "4"], [rest(busy=True, phase="recovering", message="on the way back"), rest()],
                 '{"action":"rollback","sequence":4}')):
            with self.subTest(arguments=arguments, replies=replies):
                code, output, asked = run(replies, *arguments)
                self.assertEqual((code, asked), (0, [sent]), output)
                self.assertTrue(output.endswith(render(messages["done"]) + "\n"), output)
                self.assertEqual(status.read_text().count("\n"), 1, "it did not wait until the service was at rest")
                self.assertNotIn("diagnostic.json", output)
        for arguments, last in ((["check"], rest(phase="failed")), (["check"], rest(phase="failed", withheld=7)),
                                # An older download that is still there is no sign that this one worked.
                                (["download"], rest(phase="failed")), (["download"], rest(downloaded=None, phase="ready")),
                                (["install", "--sequence", "7"], rest(phase="recovered")), (["install", "--sequence", "7"], rest(phase="failed")),
                                (["install", "--sequence", "7"], rest(phase="deferred")), (["rollback", "--sequence", "4"], rest(phase="opening"))):
            with self.subTest(arguments=arguments, last=last):
                code, output, _ = run([last], *arguments)
                self.assertEqual(code, 1, output)
                # The sentence of the service alone, not the whole status to search it in.
                self.assertIn("\nsaid by the service\n", output)
                self.assertNotIn(last, output)
                self.assertIn(render(messages["step_failed"]), output)
        code, output, _ = run([rest(phase="recovery_failed")], "install", "--sequence", "7")
        self.assertEqual(code, 1, output)
        self.assertNotIn(render(messages["step_failed"]), output)
        self.assertIn(render(messages["closed"], str(self.instance), str(self.instance), self.command, str(self.instance)), output)
        # Without the folder the command would start the service of the default one.
        self.assertIn(f'{self.command} updates start --directory "{self.instance}"', output)
        # A service that has given up refuses every step: the advice comes without asking for one.
        (self.instance / "updater").mkdir()
        (self.instance / "updater/state.json").write_text('{"phase":"recovery_failed"}')
        for arguments in (["check"], ["install"]):
            with self.subTest(arguments=arguments):
                code, output, asked = run([rest(phase="recovery_failed")], *arguments)
                self.assertEqual((code, asked), (1, []), output)
                self.assertIn(render(messages["closed"], str(self.instance), str(self.instance), self.command, str(self.instance)), output)
        (self.instance / "updater/state.json").unlink()
        for said, shown in (('failed: invalid "x" here', "failed: invalid `x` here"), ("", None)):
            with self.subTest(said=said):
                last = rest(phase="failed", message=said)
                code, output, _ = run([last], "check")
                self.assertEqual(code, 1, output)
                self.assertIn("\n" + (shown or last) + "\n", output)
        # A try that did not get through is said once, while the command goes on waiting with the service.
        stuck = [rest(busy=True, phase="recovering", message=retry)] * 2 + [rest(busy=True, phase="opening", message=retry),
                                                                             rest(phase="recovered")]
        code, output, _ = run(stuck, "install", "--sequence", "7")
        self.assertEqual(code, 1, output)
        self.assertEqual(output.count(render(messages["retrying"], str(self.instance))), 1, output)
        # With the installed version unknown, what is loaded may be older: a person names it.
        code, output, asked = run([rest(phase="failed", withheld=7, message=unknown)], "install")
        self.assertEqual((code, asked), (1, []), output)
        self.assertIn(render(messages["version_unknown"], self.command, ""), output)
        # After a change by hand nothing is loaded any more: a number alone would be refused, so loading comes first.
        code, output, asked = run([rest(downloaded=None, phase="failed", withheld=8, message=unknown)], "install")
        self.assertEqual((code, asked), (1, []), output)
        self.assertIn(render(messages["nothing_downloaded"], self.command, ""), output)
        folder = ["--directory", str(self.instance)]
        for arguments, key, values in ((["install"], "nothing_downloaded", [self.command, ""]), (["rollback"], "sequence_needed", []),
                                       # Without the folder the command would look at the default installation.
                                       (["install", *folder], "nothing_downloaded", [self.command, f' --directory "{self.instance}"'])):
            with self.subTest(arguments=arguments):
                code, output, asked = run([rest(downloaded=None)], *arguments)
                self.assertEqual((code, asked), (1, []), output)
                self.assertIn(render(messages[key], *values), output)

    def test_in_the_source_tree_the_messages_still_name_dot_slash_lumen(self):
        instance = self.data / "lumen-server/instance"
        instance.mkdir(parents=True)
        (instance / ".lumen-install.json").touch()
        code, output = self.run_launcher(ROOT / "deploy/container/updates", "start")
        self.assertEqual(code, 1, output)
        self.assertIn(render(merged("updates")["en"]["compose_missing"], "./lumen", ""), output)

    def test_the_steps_of_the_package_count_from_one_to_two(self):
        for language, locale in (("en", ENGLISH), ("de", GERMAN)):
            code, output = self.run_launcher(self.package / "lumen", "install", language=locale)
            self.assertEqual(code, 0, output)
            lines = output.splitlines()
            for key, number in (("step_prepare", "1"), ("step_start", "2")):
                self.assertIn(render(merged("lumen")[language][key], number, "2"), lines)
            self.assertFalse([line for line in lines if re.match(r"[34]/4 ", line)], output)
        code, output = self.run_launcher(self.package / "lumen", "start")
        self.assertIn(render(merged("lumen")["en"]["step_start"], "1", "1"), output.splitlines())


class LanguageTests(unittest.TestCase):
    """The language of the messages of install.sh, ./lumen and ./lumen updates: one rule, one table each, never mixed."""

    # The first of LC_ALL, LC_MESSAGES and LANG that is not empty decides; "de" at its beginning means German.
    CASES = (
        ({}, "en"), ({"LANG": "C"}, "en"), ({"LANG": "C.UTF-8"}, "en"), ({"LANG": "POSIX"}, "en"), ({"LANG": "en_US.UTF-8"}, "en"),
        ({"LANG": "fr_FR.UTF-8"}, "en"), ({"LANG": "de_DE.UTF-8"}, "de"), ({"LANG": "de"}, "de"), ({"LANG": "de_AT@euro"}, "de"),
        ({"LC_ALL": "de_DE.UTF-8"}, "de"), ({"LC_MESSAGES": "de_CH"}, "de"),
        ({"LANG": "de_DE.UTF-8", "LC_ALL": "C"}, "en"), ({"LANG": "en_US.UTF-8", "LC_MESSAGES": "de_DE.UTF-8"}, "de"),
        ({"LC_ALL": "en_GB", "LC_MESSAGES": "de_DE", "LANG": "de_DE"}, "en"), ({"LC_MESSAGES": "C", "LANG": "de_DE.UTF-8"}, "en"),
        ({"LC_ALL": "", "LC_MESSAGES": "", "LANG": "de_DE.UTF-8"}, "de"), ({"LC_ALL": "", "LC_MESSAGES": "de_DE", "LANG": "C"}, "de"),
    )
    # A call of each program that ends with one message, and the key of it.
    CALLS = {
        "install.sh": (["bash", str(INSTALL), "--nope"], "option_unknown", "Lumen: "),
        "lumen": (["sh", str(LAUNCHER), "--nope"], "unknown_command", "Lumen: "),
        "updates": (["sh", str(UPDATES), "status", "--nope"], "option_unknown", "Lumen Updates: "),
    }

    def test_each_program_picks_its_language_by_the_same_rule(self):
        with tempfile.TemporaryDirectory(prefix="lumen-language-test-") as home:
            for program, (command, key, prefix) in self.CALLS.items():
                messages = merged(program)
                # The launcher of the source tree names itself ./lumen.
                values = {"option_unknown": ("--nope",), "unknown_command": ("./lumen",)}.get(key, ())
                for locale, language in self.CASES:
                    env = {"PATH": os.environ["PATH"], "HOME": home, **locale}
                    result = subprocess.run(command, env=env, capture_output=True, text=True)
                    # bash itself warns when this computer has not got the locale that is named.
                    stderr = "".join(line for line in result.stderr.splitlines(True) if "warning: setlocale" not in line)
                    expected = prefix + render(messages[language][key], *values) + "\n"
                    self.assertEqual((result.returncode, stderr), (1, expected), f"{program} {locale}")

    def test_every_message_is_in_both_languages_with_the_same_values(self):
        for program in PROGRAMS:
            messages = merged(program)
            self.assertTrue(messages["de"], program)
            self.assertEqual(sorted(messages["de"]), sorted(messages["en"]), program)
            for key, german in messages["de"].items():
                english = messages["en"][key]
                self.assertEqual(german.count("%s"), english.count("%s"), f"{program}.{key}: values differ")
                self.assertEqual(german.count("\\n"), english.count("\\n"), f"{program}.{key}: lines differ")
                for fmt in (german, english):
                    self.assertRegex(fmt, r"^(?:[^%\\]|%s|\\n)*$", f"{program}.{key}: only %s and \\n are allowed")

    def test_the_code_asks_for_messages_that_exist_and_has_no_text_of_its_own(self):
        for program, paths in PROGRAMS.items():
            keys = set(merged(program)["de"])
            asked = set()
            for path in paths:
                for number, line in enumerate(path.read_text().splitlines(), 1):
                    if re.match(r"^\s+(de|en)\.", line) or line.lstrip().startswith("#"):
                        continue
                    self.assertTrue(line.isascii(), f"{path.name}:{number}: text outside the table: {line.strip()[:70]}")
                    self.assertNotRegex(line, r"\b(?:say|fail)\s+[\"'](?!\$@)", f"{path.name}:{number}: text outside the table")
                    asked |= set(re.findall(r"\b(?:say|fail|text)\s+([a-z][a-z0-9_]*)\b", line))
            self.assertEqual(sorted(asked - keys), [], f"{program}: messages asked for but not in the table")
            self.assertEqual(sorted(keys - asked), [], f"{program}: messages in the table that nothing uses")

    def test_every_call_of_the_helper_program_passes_the_language_on(self):
        # rust/src/container_install.rs prints in the language of LUMEN_LANG and in English without it.
        calls = [line for path in PROGRAMS["lumen"] for line in path.read_text().splitlines()
                 if re.search(r"container-install|build_tag\" preflight", line) and not line.lstrip().startswith("#")]
        self.assertEqual(len(calls), 5, calls)
        for line in calls:
            self.assertIn('LUMEN_LANG=$lang', line)

    def test_no_message_mixes_the_languages(self):
        for program in PROGRAMS:
            for key, german in merged(program)["de"].items():
                english = merged(program)["en"][key]
                self.assertNotEqual(german, english, f"{program}.{key}: not translated")
                self.assertIsNone(re.search("[äöüÄÖÜß„“]", english), f"{program}.{key}: German characters in the English text")
                for piece in QUOTED:
                    german, english = german.replace(piece, ""), english.replace(piece, "")
                self.assertIsNone(GERMAN_WORDS.search(english), f"{program}.{key}: German words in the English text")
                self.assertIsNone(ENGLISH_WORDS.search(german), f"{program}.{key}: English words in the German text")

    def test_the_words_of_the_interface_are_used(self):
        # One thing, one word: the English texts say what the web interface says (web/src/en.json).
        english = " ".join(merged("lumen")["en"].values()) + " ".join(merged("updates")["en"].values())
        for word in ("update service", "Settings → Administration → Server updates", "setup link", "certificate", "data folder", "device"):
            self.assertIn(word, english)
        for gone in ("Updater", "updater service", "set-up link", "installation link", "Private installation"):
            self.assertNotIn(gone, english.replace("Updater-", ""))

    def test_the_two_wordings_that_beginners_did_not_understand(self):
        for program, key in (("lumen", "step_prepare"), ("lumen", "update_keeps_version")):
            for language in ("de", "en"):
                text = merged(program)[language][key]
                self.assertNotRegex(text, r"(?i)private|Images und Einstellungen|übernommen")
        self.assertEqual(merged("lumen")["en"]["step_prepare"], "%s/%s · Prepare the installation …")
        self.assertEqual(merged("lumen")["de"]["step_prepare"], "%s/%s · Installation vorbereiten …")
        # What happens, and what to do: the running version stays, newer ones come from the update service.
        self.assertIn("Neue Versionen installierst du unter Einstellungen → Verwaltung → Serverupdates", merged("lumen")["de"]["update_keeps_version"])
        self.assertIn("Install newer versions under Settings → Administration → Server updates", merged("lumen")["en"]["update_keeps_version"])


if __name__ == "__main__":
    unittest.main()
