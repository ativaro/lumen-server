"""The standalone SDK is a pinned Desktop artifact, with no second authored transport."""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
payload=runpy.run_path(str(ROOT/'desktop/install.py'))['connector_payload']


def test_pinned_connector_payload_is_exact_and_complete():
    assert set(payload())=={'lumen_connect.py','lumen_connect_gui.py'}


def test_installed_connector_uses_desktop_runtime_for_both_entry_points(tmp_path, monkeypatch):
    data = tmp_path / "installed data"
    config = tmp_path / "configuration"
    prefix = data / "lumen"
    runtime = prefix / "bin" / "lumen-python"
    runtime.parent.mkdir(parents=True)
    runtime.write_text(f"#!{sys.executable}\nimport json, sys, lumen_service\n"
                       "print(json.dumps([sys.argv[1:], lumen_service.marker]))\n")
    runtime.chmod(0o755)
    files = prefix / "files"
    files.mkdir()
    (files / "appearance.py").touch()
    (files / "lumen_service.py").write_text("marker = 'from installed desktop'\n")
    commands = tmp_path / "commands"
    commands.mkdir()
    for name in ("systemctl", "xdg-mime"):
        stub = commands / name
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("PATH", str(commands))
    runpy.run_path(str(ROOT / "desktop/install.py"))["main"]()
    wrapper = prefix / "bin" / "lumen-server-connect"
    target = prefix / "server-connector"
    for options, script, args in [
        (["lumen-server://test"], "lumen_connect_gui.py", ["lumen-server://test"]),
        (["--watch"], "lumen_connect.py", ["watch"]),
    ]:
        got = json.loads(subprocess.check_output([wrapper, *options], text=True))
        assert got == [[str(target / script), *args], "from installed desktop"]
    assert (data / "applications/lumen-server-connect.desktop").is_file()
    assert f'ExecStart="{wrapper}" --watch' in (config / "systemd/user/lumen-server-connector.service").read_text()


@pytest.mark.parametrize('change',['bytes','source','extra-file','symlink'])
def test_invalid_sdk_is_refused_before_installation(tmp_path,change):
    for name in ('connector.json','lumen_connect.py','lumen_connect_gui.py'):
        shutil.copy2(ROOT/'desktop'/name,tmp_path/name)
    manifest=json.loads((tmp_path/'connector.json').read_text())
    if change=='bytes':(tmp_path/'lumen_connect.py').write_bytes(b'altered')
    elif change=='source':manifest['source']['revision']='unreviewed'
    elif change=='extra-file':manifest['files']['../outside.py']='0'*64
    else:
        (tmp_path/'lumen_connect.py').unlink();(tmp_path/'lumen_connect.py').symlink_to(ROOT/'desktop/lumen_connect.py')
    (tmp_path/'connector.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):payload(tmp_path)
