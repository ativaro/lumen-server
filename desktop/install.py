#!/usr/bin/env python3
"""Install the native connection handler alongside an existing Lumen Desktop (current user only)."""

import os
import hashlib
import json
import re
from pathlib import Path
import shlex
import shutil
import subprocess


def connector_payload(directory=None):
    """Read the reviewed Desktop artifact before changing any installed program."""
    directory=Path(directory or Path(__file__).parent)
    manifest=json.loads((directory/'connector.json').read_text())
    if (manifest.get('version')!=1 or manifest.get('source',{}).get('repository')!='lumen-desktop'
            or not re.fullmatch('[0-9a-f]{40}',manifest.get('source',{}).get('revision',''))
            or set(manifest.get('files',{}))!={'lumen_connect.py','lumen_connect_gui.py'}):
        raise ValueError('Invalid Desktop connector provenance')
    result={}
    for name,digest in manifest['files'].items():
        path=directory/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>256*1024:
            raise ValueError('Invalid Desktop connector file: '+name)
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError('Desktop connector hash mismatch: '+name)
        result[name]=data
    return result


def main():
    payload=connector_payload()
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    lumen = data / "lumen"
    runtime = lumen / "bin/lumen-python"
    if not runtime.is_file() or not all(
        (lumen / "files" / name).is_file() for name in ("appearance.py", "lumen_service.py")
    ):
        raise SystemExit("Bitte zuerst Lumen Desktop für diesen Benutzer installieren.")
    target = lumen / "server-connector"
    target.mkdir(parents=True, exist_ok=True)
    for name, content in payload.items():
        (target/name).write_bytes(content)
        (target/name).chmod(0o644)
    wrapper = lumen / "bin/lumen-server-connect"
    wrapper.write_text(
        "#!/bin/sh\nexport LUMEN_DESKTOP_FILES="
        + shlex.quote(str(lumen / "files"))
        + '\nexport PYTHONPATH="$LUMEN_DESKTOP_FILES"\n'
        + 'if [ "${1:-}" = --watch ]; then\n  exec '
        + shlex.quote(str(runtime)) + " " + shlex.quote(str(target / "lumen_connect.py")) + ' watch\nfi\nexec '
        + shlex.quote(str(runtime))
        + " "
        + shlex.quote(str(target / "lumen_connect_gui.py"))
        + ' "$@"\n'
    )
    wrapper.chmod(0o755)
    applications = data / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    escaped = str(wrapper).replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    entry = applications / "lumen-server-connect.desktop"
    entry.write_text(
        "[Desktop Entry]\nType=Application\nName=Lumen Server Connection\nName[de]=Lumen Server verbinden\n"
        "Icon=lumen\nTerminal=false\nNoDisplay=true\nMimeType=x-scheme-handler/lumen-server;\n"
        'Exec="' + escaped + '" %u\nStartupWMClass=Lumen Server Connection\n'
    )
    units = config / "systemd/user"
    units.mkdir(parents=True, exist_ok=True)

    def quote(path):
        return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    (units / "lumen-server-connector.service").write_text(
        "[Unit]\nDescription=Lumen Server desktop connection\nAfter=network-online.target\n"
        "ConditionPathExists=" + str(config / "lumen-server/connection.json").replace("%", "%%") + "\n\n"
        "[Service]\nType=simple\nExecStart="
        + quote(wrapper)
        + " --watch\n"
        "Restart=on-failure\nRestartSec=15\nUMask=0077\nNoNewPrivileges=true\n\n[Install]\nWantedBy=default.target\n"
    )
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", str(applications)], check=True)
    subprocess.run(["xdg-mime", "default", entry.name, "x-scheme-handler/lumen-server"], check=True)
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=" + env["XDG_RUNTIME_DIR"] + "/bus")
    subprocess.run(["systemctl", "--user", "daemon-reload"], env=env, check=True)
    print("Bereit. Im Server unter Geräte auf „Auf diesem Desktop verbinden“ klicken.")


if __name__ == "__main__":
    main()
