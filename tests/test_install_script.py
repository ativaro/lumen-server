"""The installation command (install.sh) and the machine check of the package launcher, against synthetic tools.

Nothing here reaches the network, Docker, apt, a registry or a real installation: curl reads files, every other tool the
script starts is a stand-in in a folder of its own that is the whole PATH.
"""

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "install.sh"
LAUNCHER = ROOT / "deploy/container/lumen"
LINK = "https://10.9.8.7/#setup=0123abcd"

UPDATES = ROOT / "deploy/container/updates"
GERMAN, ENGLISH = "de_DE.UTF-8", "C"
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
REAL = ("bash", "sh", "curl", "tar", "gzip", "sha256sum", "mktemp", "rm", "ls", "mkdir", "sed", "head", "cat", "env", "dirname", "touch", "pwd", "grep")

# One line per call goes to $FIXTURE_LOG, with the folder the call ran in.
STUBS = {
    "id": '[ "$1" = -u ] && echo "${FIXTURE_UID:-0}"',
    "ip": '[ -n "${FIXTURE_NO_ROUTE:-}" ] || echo "1.1.1.1 via 10.9.8.1 dev eth0 src 10.9.8.7 uid 0"',
    "docker": 'echo "docker $*" >> "$FIXTURE_LOG"; [ "$1 $2" = "compose version" ] && [ -e "$FIXTURE_DOCKER" ]',
    "apt-get": 'echo "apt-get $*" >> "$FIXTURE_LOG"; [ -z "${FIXTURE_APT_FAIL:-}" ] && touch "$FIXTURE_DOCKER"',
    "systemctl": 'echo "systemctl $*" >> "$FIXTURE_LOG"',
}

# The launcher of the package. `install` reads its standard input to the end, as a child of a piped script might.
PACKAGE_LAUNCHER = r'''#!/bin/sh
echo "lumen $* (in $PWD)" >> "$FIXTURE_LOG"
case "$1" in
 check) [ -z "${FIXTURE_CHECK_FAIL:-}" ] || { echo 'Lumen: Dem Prozessor fehlt AVX2, das Lumen braucht.' >&2; exit 1; } ;;
 install) cat >/dev/null; mkdir -p instance; [ -z "${FIXTURE_INSTALL_FAIL:-}" ] || { echo 'Lumen: Ein Dienst ist nicht gestartet.' >&2; exit 1; } ;;
 updates) [ -z "${FIXTURE_UPDATES_FAIL:-}" ] || { echo 'Lumen Updates: kein Zugriff auf die Registry.' >&2; exit 1; } ;;
 link) echo "https://10.9.8.7/#setup=0123abcd" ;;
esac
'''


def package(files=None):
    """The archive of a package as `container_release.pack` writes it, with a stand-in launcher."""
    files = files or {"lumen": PACKAGE_LAUNCHER.encode(), "images.env": b"LUMEN_API_IMAGE=registry.test/x@sha256:" + b"a" * 64 + b"\n"}
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo("lumen-server/" + name)
            info.size = len(data)
            info.mode = 0o755 if name == "lumen" else 0o644
            archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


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
            (self.bin / name).write_text("#!/bin/sh\n" + body + "\n")
            (self.bin / name).chmod(0o755)
        self.log = self.root / "calls.log"
        self.log.touch()
        self.release = self.root / "release"
        self.release.mkdir()
        self.directory = self.root / "srv-lumen"
        self.publish(package())

    def publish(self, archive, sums=None):
        name = "lumen-server-0123456789ab.tar.gz"
        (self.release / name).write_bytes(archive)
        (self.release / "SHA256SUMS").write_text(sums if sums is not None else hashlib.sha256(archive).hexdigest() + "  " + name + "\n")

    def run_script(self, *arguments, piped=False, extra=None, docker=False, language=GERMAN):
        """Runs install.sh as root with stand-in tools; `piped` feeds the script through a pipe like curl | bash."""
        env = {
            "PATH": str(self.bin), "HOME": str(self.root / "home"), "TMPDIR": str(self.root), "LANG": language,
            "FIXTURE_LOG": str(self.log), "FIXTURE_DOCKER": str(self.root / "docker-installed"), **(extra or {}),
        }
        if docker:
            (self.root / "docker-installed").touch()
        options = ["--package-url", "file://" + str(self.release), "--directory", str(self.directory), *arguments]
        if piped:
            command, data = ["bash", "-s", "--", *options], INSTALL.read_bytes() + b"\necho SENTINEL-AFTER-THE-SCRIPT\n"
        else:
            command, data = ["bash", str(INSTALL), *options], None
        # Without a pipe nothing is there to read: a child that waits for input must not hang the test.
        return subprocess.run(command, input=data, stdin=None if data else subprocess.DEVNULL, env=env, capture_output=True, text=False, timeout=60)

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
                         ["lumen check", "lumen install --origin https://10.9.8.7 --no-open", "lumen updates start", "lumen link"])
        self.assertLess(steps.index("lumen check"), steps.index("apt-get -o DPkg::Lock::Timeout=300 -qq update"))
        self.assertTrue(all(call.endswith(f"(in {self.directory})") for call in calls if call.startswith("lumen ") and "check" not in call))
        lines = output.rstrip().splitlines()
        self.assertEqual(lines[-4], "Lumen läuft. Hier einrichten: " + LINK, "the link is the first line of the last block")
        self.assertIn("Warnt der Browser vor dem Zertifikat", output)
        self.assertTrue((self.directory / "instance").is_dir() and (self.directory / "images.env").is_file())
        # Nothing of the download is left behind.
        self.assertEqual([p.name for p in self.root.glob("lumen-install.*")], [])

    def test_an_own_domain_passes_address_and_email_on_and_needs_no_certificate_hint(self):
        result = self.run_script("--origin", "https://lumen.example.org", "--email", "me@example.org", docker=True)
        output = self.text(result)
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("lumen install --origin https://lumen.example.org --no-open --email me@example.org", "\n".join(self.calls()))
        self.assertNotIn("apt-get", "\n".join(self.calls()), "Docker is there: nothing is installed")
        self.assertNotIn("Zertifikat", output.split("Lumen läuft.")[1])

    def test_piped_like_curl_nothing_the_script_starts_reads_the_rest_of_it(self):
        result = self.run_script(piped=True, docker=True)
        self.assertEqual(result.returncode, 0, self.text(result))
        self.assertIn("Lumen läuft. Hier einrichten: " + LINK, self.text(result))
        self.assertIn("SENTINEL-AFTER-THE-SCRIPT", self.text(result))

    def test_without_administrator_rights_nothing_happens(self):
        result = self.run_script(extra={"FIXTURE_UID": "1000"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("sudo bash", self.text(result))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.directory.exists())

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
        self.assertIn("fehlt AVX2", self.text(result))
        self.assertEqual([c.split(" (in ")[0] for c in self.calls()], ["lumen check"])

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

    def test_an_address_that_cannot_be_found_asks_for_origin(self):
        result = self.run_script(extra={"FIXTURE_NO_ROUTE": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--origin", self.text(result))
        self.assertNotIn("lumen install", "\n".join(self.calls()))

    def test_a_failed_setup_keeps_the_data_and_says_how_to_go_on(self):
        result = self.run_script(extra={"FIXTURE_INSTALL_FAIL": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("denselben Befehl noch einmal", self.text(result))
        self.assertNotIn("Lumen läuft", self.text(result))
        self.assertNotIn("updates start", "\n".join(self.calls()))

    def test_a_failing_update_service_does_not_hide_the_working_lumen(self):
        result = self.run_script(extra={"FIXTURE_UPDATES_FAIL": "1"}, docker=True)
        self.assertEqual(result.returncode, 1)
        output = self.text(result)
        self.assertIn("Lumen läuft. Hier einrichten: " + LINK, output)
        self.assertIn("Update-Dienst ließ sich nicht einschalten", output)
        self.assertIn(f"cd {self.directory} && sudo ./lumen updates start", output)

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

    def test_the_command_in_english_on_a_system_that_is_not_german(self):
        result = self.run_script(language=ENGLISH)
        output = self.text(result, "en")
        self.assertEqual(result.returncode, 0, output)
        lines = output.rstrip().splitlines()
        self.assertEqual(lines[-4], "Lumen is running. Set it up here: " + LINK)
        self.assertEqual(lines[-3:], ["The link is meant for you only.",
                                      "If the browser warns about the certificate, Lumen issued it itself (see the note above).",
                                      f"Manage: cd {self.directory} && sudo ./lumen status | logs | stop | start"])
        for sentence in ("Lumen: Downloading the checked installation package …", "Lumen: Installing Docker from the Ubuntu package sources …",
                         "Lumen: Setup is running (https://10.9.8.7) …", "Lumen: Turning on the update service …"):
            self.assertIn(sentence, output)

    def test_the_failures_in_english(self):
        def failing(sentence, *arguments, **options):
            (self.root / "docker-installed").unlink(missing_ok=True)
            result = self.run_script(*arguments, language=ENGLISH, **options)
            self.assertEqual(result.returncode, 1, sentence)
            self.assertIn(sentence, self.text(result, "en"))

        failing("Lumen: The command needs administrator rights", extra={"FIXTURE_UID": "1000"})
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

    def test_the_address_of_the_package_is_written_once_and_the_readme_names_the_same_command(self):
        text = INSTALL.read_text()
        self.assertEqual([line for line in text.splitlines() if line.startswith("package_url=")].__len__(), 1)
        command = next(line for line in text.splitlines() if line.startswith("#   curl -fsSL "))[4:]
        self.assertIn(command, (ROOT / "README.md").read_text())
        # One repository holds this script (root of `main`) and the package (its latest release): one name, written in these places.
        repository = re.search(r"^package_url=https://github\.com/([^/]+/[^/]+)/releases/", text, re.M)[1]
        self.assertEqual(repository, "ativaro/lumen-server")
        self.assertIn(f"https://raw.githubusercontent.com/{repository}/main/install.sh", command)
        self.assertNotIn("ativaro/lumen-install", text + (ROOT / "README.md").read_text())
        for gone in ("--auth-file", "Forgejo", "git.", "read -r", "/dev/tty"):
            self.assertNotIn(gone, text)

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
        for name in ("sh", "dirname", "cat"):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "uname").write_text('#!/bin/sh\ncase "$1" in -s) echo Linux;; -m) echo "$FIXTURE_ARCH";; -r) echo "$FIXTURE_KERNEL";; esac\n')
        (self.bin / "nproc").write_text('#!/bin/sh\necho "$FIXTURE_CORES"\n')
        (self.bin / "grep").write_text('#!/bin/sh\n[ "$*" = "-qw avx2 /proc/cpuinfo" ] && [ -n "$FIXTURE_NO_AVX2" ] && exit 1\nexit 0\n')
        for name in ("uname", "nproc", "grep"):
            (self.bin / name).chmod(0o755)
        self.package = self.root / "package"
        self.package.mkdir()
        shutil.copy(LAUNCHER, self.package / "lumen")

    def check(self, arch="x86_64", cores="2", kernel="6.12.0", avx2=True, language=GERMAN):
        env = {"PATH": str(self.bin), "HOME": str(self.root), "LANG": language, "FIXTURE_ARCH": arch, "FIXTURE_CORES": cores,
               "FIXTURE_KERNEL": kernel, "FIXTURE_NO_AVX2": "" if avx2 else "1"}
        result = subprocess.run(["sh", str(self.package / "lumen"), "check"], env=env, capture_output=True, text=True)
        return result.returncode, result.stdout + result.stderr

    def test_a_machine_that_meets_every_rule_passes_in_silence(self):
        for kernel in ("6.12.0", "6.17.0-1-generic", "7.0.1", "10.1"):
            self.assertEqual(self.check(kernel=kernel), (0, ""), kernel)
        self.assertEqual(self.check(arch="amd64", cores="64"), (0, ""))

    def test_each_failing_rule_gets_one_clear_sentence(self):
        for arguments, sentence in (
            ({"cores": "1"}, "nur einen Prozessorkern, Lumen braucht mindestens zwei"),
            ({"avx2": False}, "Dem Prozessor fehlt AVX2"),
            ({"kernel": "6.8.0-45-generic"}, "Linux-Kern dieses Rechners (6.8.0-45-generic) ist zu alt"),
            ({"kernel": "5.15.0"}, "Ubuntu Server 26.04 LTS"),
            ({"arch": "aarch64"}, "x86_64"),
        ):
            code, text = self.check(**arguments)
            self.assertEqual(code, 1, arguments)
            self.assertIn(sentence, text)
            self.assertTrue(text.startswith("Lumen: ") and text.count("\n") == 1, text)

    def test_the_first_failing_rule_is_the_one_reported(self):
        self.assertIn("Prozessorkern", self.check(cores="1", avx2=False, kernel="5.4.0")[1])
        self.assertIn("AVX2", self.check(avx2=False, kernel="5.4.0")[1])

    def test_the_same_sentences_in_english_for_a_system_that_is_not_german(self):
        for arguments, sentence in (
            ({"cores": "1"}, "only one processor core, and Lumen needs at least two"),
            ({"avx2": False}, "The processor lacks AVX2"),
            ({"kernel": "6.8.0-45-generic"}, "The Linux kernel of this computer (6.8.0-45-generic) is too old"),
            ({"kernel": "5.15.0"}, "Ubuntu Server 26.04 LTS"),
            ({"arch": "aarch64"}, "x86_64"),
        ):
            for language in (ENGLISH, "en_US.UTF-8", ""):
                code, text = self.check(language=language, **arguments)
                self.assertEqual(code, 1, arguments)
                self.assertIn(sentence, text)
                self.assertTrue(text.startswith("Lumen: ") and text.count("\n") == 1, text)
                self.assertEqual(foreign("lumen", text, "en"), [], text)
        code, text = self.check(cores="1")
        self.assertEqual(foreign("lumen", text, "de"), [], text)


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
                values = ("--nope",) if key == "option_unknown" else ()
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
        for word in ("update service", "Settings → Server → Updates", "setup link", "certificate", "data folder", "devices"):
            self.assertIn(word, english)
        for gone in ("Updater", "updater service", "set-up link", "installation link", "Private installation"):
            self.assertNotIn(gone, english.replace("Updater-", ""))

    def test_the_two_wordings_that_beginners_did_not_understand(self):
        for program, key in (("lumen", "step_prepare"), ("lumen", "update_keeps_version")):
            for language in ("de", "en"):
                text = merged(program)[language][key]
                self.assertNotRegex(text, r"(?i)private|Images und Einstellungen|übernommen")
        self.assertEqual(merged("lumen")["en"]["step_prepare"], "3/4 · Prepare the installation …")
        self.assertEqual(merged("lumen")["de"]["step_prepare"], "3/4 · Installation vorbereiten …")
        # What happens, and what to do: the running version stays, newer ones come from the update service.
        self.assertIn("Neue Versionen installierst du unter Einstellungen → Server → Updates", merged("lumen")["de"]["update_keeps_version"])
        self.assertIn("Install newer versions under Settings → Server → Updates", merged("lumen")["en"]["update_keeps_version"])


if __name__ == "__main__":
    unittest.main()
