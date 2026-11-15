"""Run the private installer against synthetic tools; never contact a registry or Docker."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
REVISION = "cf2ee4f56ecb2c14d7313654047dd0eb30e850df"
PACKAGE_SHA = "75601ecc51d3e8562288a937127e9cf732442dc56e99c55858f08267d6074826"
USERNAME = "fixtureuser"
TOKEN = "SyntheticPrivateToken0123456789"
AUTH = base64.b64encode((USERNAME + ":" + TOKEN).encode()).decode()

TOOL = r'''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
event = {"tool": name, "args": args, "env": dict(os.environ)}
if name == "curl":
    config = args[args.index("--config") + 1] if "--config" in args else None
    if config and config != "-":
        path = pathlib.Path(config)
        event.update(config=config, config_mode=path.stat().st_mode & 0o777,
                     config_text=path.read_text())
    elif config == "-":
        event["config_text"] = sys.stdin.read()
with open(os.environ["FIXTURE_LOG"], "a") as stream:
    stream.write(json.dumps(event) + "\n")
if name == "curl":
    if os.environ.get("FIXTURE_CURL_FAIL"):
        sys.exit(22)
    output = next((args[i + 1] for i, value in enumerate(args)
                   if value in ("-o", "--output")), None)
    if output is None:
        # curl also accepts an output path in its private configuration.
        import re
        match = re.search(r'^\s*output\s*=\s*"([^"]+)"', event.get("config_text", ""), re.M)
        output = match.group(1) if match else None
    if output:
        shutil.copyfile(os.environ["FIXTURE_ARCHIVE"], output)
    else:
        sys.stdout.buffer.write(pathlib.Path(os.environ["FIXTURE_ARCHIVE"]).read_bytes())
elif name == "docker" and "login" in args:
    sys.exit("fixture: docker login may retain credentials through a helper")
'''

LAUNCHER = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
event = {"tool":"package", "args":args, "env":dict(os.environ)}
if args and args[0] == "install":
    config = pathlib.Path(os.environ["DOCKER_CONFIG"])
    config_file = config / "config.json"
    event.update(docker_config=str(config), config_exists=config.is_dir(),
                 config_mode=config.stat().st_mode & 0o777,
                 config_file_mode=config_file.stat().st_mode & 0o777,
                 config_text=config_file.read_text())
    if not json.loads(event["config_text"]).get("auths", {}).get("git.example.com", {}).get("auth"):
        sys.exit("fixture: temporary registry authentication is missing")
with open(os.environ["FIXTURE_LOG"], "a") as stream:
    stream.write(json.dumps(event) + "\n")
if os.environ.get("FIXTURE_PACKAGE_FAIL"):
    sys.exit(37)
if "--directory" not in args:
    sys.exit("fixture: installation directory was not forwarded")
directory = pathlib.Path(args[args.index("--directory") + 1])
directory.mkdir(parents=True, exist_ok=True)
state = directory / "retained-state"
if not state.exists():
    state.write_text("first installation\n")
'''

SOURCE = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FIXTURE_LOG"], "a") as stream:
    stream.write(json.dumps({"tool":"source", "args":sys.argv[1:]}) + "\n")
'''


class PrivateInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="lumen-installer-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.tmp = self.root / "tmp"
        self.tmp.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.base = self.data / "lumen-server"
        self.release = self.base / "releases" / REVISION
        self.log = self.root / "calls.jsonl"
        self.auth = self.root / "auth"
        self.auth.write_text(USERNAME + "\n" + TOKEN + "\n")
        self.auth.chmod(0o600)
        for name in ("curl", "docker"):
            path = self.bin / name
            path.write_text(TOOL)
            path.chmod(0o755)
        self.archive = self.root / "package.tar.gz"
        images = {name: "git.example.com/fixture/" + name + "@sha256:" + "a" * 64
                  for name in ("api", "web", "db", "rest")}
        files = {
            "lumen": LAUNCHER.encode(),
            "compose.yaml": b"services: {}\n",
            "images.env": "".join("LUMEN_" + name.upper() + "_IMAGE=" + value + "\n"
                                   for name, value in images.items()).encode(),
            "README.md": b"Synthetic fixture package.\n",
            "LICENSE": b"Synthetic fixture.\n",
            "THIRD_PARTY_NOTICES.md": b"Synthetic fixture.\n",
        }
        manifest = {"format": 1, "revision": REVISION,
                    "images": images,
                    "files": {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}}
        files["release.json"] = (json.dumps(manifest) + "\n").encode()
        with tarfile.open(self.archive, "w:gz") as archive:
            for name, body in files.items():
                entry = tarfile.TarInfo("lumen-server/" + name)
                entry.mode = 0o755 if name == "lumen" else 0o644
                entry.size = len(body)
                archive.addfile(entry, io.BytesIO(body))
        self.installer = self.root / "install.sh"
        source = (ROOT / "install.sh").read_text()
        # Only the pinned archive hash changes; URL, validation and all behavior stay real.
        self.installer.write_text(source.replace(PACKAGE_SHA, hashlib.sha256(self.archive.read_bytes()).hexdigest()))
        self.installer.chmod(0o755)
        (self.root / "install-source.sh").write_text(SOURCE)
        (self.root / "install-source.sh").chmod(0o755)
        self.env = {"PATH": str(self.bin) + ":/usr/bin:/bin", "HOME": str(self.home),
                    "XDG_DATA_HOME": str(self.data), "TMPDIR": str(self.tmp), "LANG": "C.UTF-8",
                    "FIXTURE_LOG": str(self.log), "FIXTURE_ARCHIVE": str(self.archive)}

    def run_installer(self, *args, auth=True, env=None):
        command = ["bash", str(self.installer)]
        if auth:
            command += ["--auth-file", str(self.auth)]
        result = subprocess.run(command + list(args), cwd=self.root, env=self.env | (env or {}),
                                text=True, capture_output=True, timeout=15, start_new_session=True)
        # Synthetic tokens must not leak even on rejected input and errors.
        self.assertNotIn(TOKEN, result.stdout + result.stderr)
        self.assertNotIn(AUTH, result.stdout + result.stderr)
        return result

    def events(self, tool=None):
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [row for row in rows if tool is None or row["tool"] == tool]

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_credentials_cleaned(self):
        for event in self.events():
            self.assertNotIn(TOKEN, json.dumps(event.get("args", [])))
            self.assertNotIn(TOKEN, json.dumps(event.get("env", {})))
            self.assertNotIn(AUTH, json.dumps(event.get("args", [])))
            self.assertNotIn(AUTH, json.dumps(event.get("env", {})))
            if "config" in event:
                self.assertEqual(event["config_mode"] & 0o077, 0)
                self.assertFalse(Path(event["config"]).exists(), "curl credential file was retained")
            if "docker_config" in event:
                self.assertTrue(event["config_exists"])
                self.assertEqual(event["config_mode"] & 0o077, 0)
                self.assertEqual(event["config_file_mode"], 0o600)
                self.assertFalse(Path(event["docker_config"]).exists(), "Docker credential directory was retained")
        self.assertEqual(list(self.tmp.iterdir()), [], "temporary installation credentials/files were retained")

    def test_default_installs_verified_private_package_and_persistent_wrapper(self):
        self.assert_success(self.run_installer())
        calls = self.events("package")
        self.assertEqual(len(calls), 1)
        self.assertEqual(Path(calls[0]["args"][calls[0]["args"].index("--directory") + 1]), self.base / "instance")
        self.assertTrue((self.release / "lumen").is_file())
        self.assertTrue(os.access(self.base / "lumen", os.X_OK))
        self.assertFalse(self.events("source"))
        curl = self.events("curl")
        self.assertTrue(curl)
        for call in curl:
            self.assertIn("--config", call["args"])
            self.assertFalse({"-k", "--insecure", "-L", "--location", "--location-trusted"} & set(call["args"]))
            request = " ".join(call["args"]) + call.get("config_text", "")
            self.assertIn("https://git.example.com/", request)
            self.assertIn("/private-installer-20261024/lumen-server-cf2ee4f56ecb.tar.gz", request)
        self.assert_credentials_cleaned()
        wrapper = subprocess.run([str(self.base / "lumen"), "status"], env=self.env,
                                 capture_output=True, text=True, timeout=10)
        self.assert_success(wrapper)
        self.assertEqual(self.events("package")[-1]["args"][0], "status")

    def test_options_reach_package_unchanged_without_auth_option(self):
        directory = self.root / "selected instance"
        options = ["--directory", str(directory), "--origin", "https://lumen.example.test",
                   "--bind", "0.0.0.0", "--name", "lumen-fixture", "--email", "owner@example.test"]
        self.assert_success(self.run_installer(*options))
        args = self.events("package")[-1]["args"]
        for option in ("--directory", "--origin", "--bind", "--name", "--email"):
            self.assertIn(option, args)
            self.assertEqual(args[args.index(option) + 1], options[options.index(option) + 1])
        self.assertNotIn("--auth-file", args)
        self.assert_credentials_cleaned()

    def test_registry_authentication_uses_temporary_config_without_docker_login(self):
        self.assert_success(self.run_installer())
        package = self.events("package")[0]
        config = json.loads(package["config_text"])
        self.assertEqual(config, {"auths": {"git.example.com": {"auth": AUTH}}})
        self.assertNotEqual(package["docker_config"], str(self.home / ".docker"))
        self.assertFalse([row for row in self.events("docker") if "login" in row["args"]])
        self.assertFalse((self.home / ".docker" / "config.json").exists())
        self.assert_credentials_cleaned()

    def test_archive_authentication_is_in_private_curl_config_only(self):
        self.assert_success(self.run_installer())
        config = "\n".join(event.get("config_text", "") for event in self.events("curl"))
        basic = base64.b64encode((USERNAME + ":" + TOKEN).encode()).decode()
        self.assertTrue(USERNAME + ":" + TOKEN in config or basic in config,
                        "archive download did not use the requested synthetic account")
        self.assert_credentials_cleaned()

    def test_wrong_archive_checksum_never_runs_package(self):
        self.archive.write_bytes(self.archive.read_bytes() + b"changed download")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.events("package"))
        self.assertFalse((self.base / "instance" / "retained-state").exists())
        self.assert_credentials_cleaned()

    def test_repeated_install_keeps_instance_contents(self):
        self.assert_success(self.run_installer())
        state = self.base / "instance" / "retained-state"
        state.write_text("user-owned state must survive\n")
        self.assert_success(self.run_installer())
        self.assertEqual(state.read_text(), "user-owned state must survive\n")
        self.assertEqual(len(self.events("package")), 2)
        self.assert_credentials_cleaned()

    def test_persistent_wrapper_keeps_nested_update_command_and_directory(self):
        self.assert_success(self.run_installer())
        result = subprocess.run([str(self.base / "lumen"), "updates", "check"], env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.events("package")[-1]["args"],
                         ["updates", "check", "--directory", str(self.base / "instance")])

    def test_modified_existing_package_is_rejected_without_replacement(self):
        self.assert_success(self.run_installer())
        readme = self.release / "README.md"
        readme.write_text("changed existing package\n")
        previous_runs = len(self.events("package"))
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertEqual(readme.read_text(), "changed existing package\n")
        self.assertEqual(len(self.events("package")), previous_runs)
        self.assert_credentials_cleaned()

    def test_foreign_existing_release_directory_is_preserved(self):
        self.release.mkdir(parents=True)
        foreign = self.release / "foreign"
        foreign.write_text("do not delete")
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertEqual(foreign.read_text(), "do not delete")
        self.assertFalse(self.events("package"))
        self.assert_credentials_cleaned()

    def test_symlinked_release_directory_is_rejected(self):
        self.release.parent.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        self.release.symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.events("package"))

    def test_source_mode_delegates_arguments_without_private_download(self):
        args = ["--origin", "https://source.example.test", "--legacy-option", "value with spaces"]
        self.assert_success(self.run_installer("--from-source", *args, auth=False))
        self.assertEqual(self.events("source"), [{"tool": "source", "args": args}])
        self.assertFalse(self.events("curl"))
        self.assertFalse(self.events("docker"))
        self.assertFalse(self.events("package"))

    def test_readonly_private_auth_file_is_accepted(self):
        self.auth.chmod(0o400)
        self.assert_success(self.run_installer())
        self.assert_credentials_cleaned()

    def test_invalid_auth_file_contents_fail_before_network_or_docker(self):
        for contents in ("", USERNAME + "\n", USERNAME + "\n" + "a" * 15 + "\n",
                         USERNAME + "\n" + "a" * 257 + "\n", USERNAME + "\ninvalid-token-value\n",
                         USERNAME + "\n" + TOKEN + "\nextra\n", "\n" + TOKEN + "\n",
                         'bad"user\n' + TOKEN + "\n"):
            with self.subTest(contents_length=len(contents)):
                self.auth.write_text(contents)
                self.assertNotEqual(self.run_installer().returncode, 0)
                self.assertFalse(self.events("curl"))
                self.assertFalse(self.events("docker"))
                self.assertFalse(self.events("package"))

    def test_shared_or_executable_auth_file_is_rejected(self):
        for mode in (0o644, 0o660, 0o700, 0o777):
            with self.subTest(mode=oct(mode)):
                self.auth.chmod(mode)
                self.assertNotEqual(self.run_installer().returncode, 0)
                self.assertFalse(self.events("curl"))
                self.assertFalse(self.events("docker"))

    def test_missing_or_directory_auth_file_is_rejected(self):
        self.auth.unlink()
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.auth.mkdir()
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertFalse(self.events("curl"))
        self.assertFalse(self.events("docker"))

    def test_symlinked_auth_file_is_rejected(self):
        actual = self.root / "actual-auth"
        self.auth.rename(actual)
        self.auth.symlink_to(actual)
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertFalse(self.events("curl"))
        self.assertFalse(self.events("docker"))
        self.assertEqual(actual.read_text(), USERNAME + "\n" + TOKEN + "\n")

    @unittest.skipUnless(os.geteuid() == 0, "changing a fixture file owner needs root")
    def test_other_users_auth_file_is_rejected(self):
        os.chown(self.auth, 65534, 65534)
        self.assertNotEqual(self.run_installer().returncode, 0)
        self.assertFalse(self.events("curl"))
        self.assertFalse(self.events("docker"))

    def test_missing_auth_without_terminal_fails_without_network(self):
        self.assertNotEqual(self.run_installer(auth=False).returncode, 0)
        self.assertFalse(self.events("curl"))
        self.assertFalse(self.events("docker"))

    def test_download_failure_cleans_up_private_credentials(self):
        self.assertNotEqual(self.run_installer(env={"FIXTURE_CURL_FAIL": "1"}).returncode, 0)
        self.assertFalse(self.events("package"))
        self.assert_credentials_cleaned()

    def test_existing_docker_configuration_is_unchanged_on_success_and_failure(self):
        existing = self.home / ".docker"
        existing.mkdir()
        config = existing / "config.json"
        original = '{"credsStore":"fixture-helper","auths":{"other.example":{"auth":"existing"}}}\n'
        config.write_text(original)
        for failure in ("", "1"):
            with self.subTest(package_failure=bool(failure)):
                result = self.run_installer(env={"DOCKER_CONFIG": str(existing),
                                                 "FIXTURE_PACKAGE_FAIL": failure})
                self.assertEqual(result.returncode == 0, not failure, result.stderr)
                self.assertEqual(config.read_text(), original)
                self.assertNotEqual(self.events("package")[-1]["docker_config"], str(existing))
                self.assertFalse([row for row in self.events("docker") if "login" in row["args"]])
                self.assert_credentials_cleaned()

    def test_package_failure_cleans_up_private_credentials(self):
        self.assertNotEqual(self.run_installer(env={"FIXTURE_PACKAGE_FAIL": "1"}).returncode, 0)
        self.assertTrue(self.events("package"))
        self.assert_credentials_cleaned()


if __name__ == "__main__":
    unittest.main()
