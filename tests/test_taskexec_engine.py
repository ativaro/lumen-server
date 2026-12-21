"""Request shapes checked in full by the Rust payload contract test."""
import json
from pathlib import Path

import pytest

PAYLOADS = Path(__file__).parent / "fixtures/taskexec/payloads.json"


@pytest.mark.parametrize("name", ["plain", "native", "routine", "schema_free", "explicit-memory"])
def test_capture_covers_each_run_shape(name):
    row, = [item for item in json.loads(PAYLOADS.read_text()) if item["name"] == name]
    assert row["payload"]["parts"][-1] == {"type": "text", "text": row["task"]["prompt"]}
    if name == "explicit-memory":
        assert row["payload"]["agent"] == "lumen-native"
        assert row["payload"]["model"] == {"providerID": "fixture", "modelID": "organization/model"}
        assert "This person allows learning" not in row["payload"]["system"]
