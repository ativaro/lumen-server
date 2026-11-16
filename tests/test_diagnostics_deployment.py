import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


@pytest.fixture
def helm():
    binary = os.environ.get("HELM_BINARY") or shutil.which("helm")
    if not binary:
        pytest.skip("Helm is required for the deployment contract")
    return binary


def render(helm, origin):
    root = Path(__file__).resolve().parents[1]
    return subprocess.run([helm, "template", "lumen", str(root / "deploy/charts/lumen-server"),
        "--namespace", "lumen-test", "--show-only", "templates/diagnostics.yaml",
        "--set", "server.origin=https://lumen.example.org", "--set", "diagnostics.enabled=true",
        "--set", "diagnostics.origin=" + origin, "--set", "diagnostics.existingSecret=operator-config",
        "--set", "ingress.enabled=true"], text=True, capture_output=True)


def test_independent_service_has_only_named_pod_reads_and_its_own_config(helm):
    result = render(helm, "https://recovery.example.org")
    assert result.returncode == 0, result.stderr
    objects = list(yaml.safe_load_all(result.stdout))
    role = next(obj for obj in objects if obj["kind"] == "Role")
    assert role["rules"] == [{"apiGroups": [""], "resources": ["pods"],
        "resourceNames": ["lumen-app-0", "lumen-db-0"], "verbs": ["get"]}]
    pod = next(obj for obj in objects if obj["kind"] == "Deployment")["spec"]["template"]["spec"]
    assert {volume["name"] for volume in pod["volumes"]} == {"web", "config"}
    assert all(not volume.get("persistentVolumeClaim") for volume in pod["volumes"])
    assert len(pod["containers"]) == 1
    process = pod["containers"][0]
    assert not process.get("env") and not process.get("envFrom")
    assert process["command"] == ["/usr/local/bin/lumen-backend", "diagnostics", "serve", "/run/lumen-diagnostics"]
    assert process["securityContext"]["readOnlyRootFilesystem"]
    assert process["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert next(obj for obj in objects if obj["kind"] == "Service")["spec"]["type"] == "ClusterIP"


@pytest.mark.parametrize("origin", ["http://recovery.example.org", "https://lumen.example.org"])
def test_operator_entry_rejects_insecure_or_application_origin(helm, origin):
    assert render(helm, origin).returncode != 0
