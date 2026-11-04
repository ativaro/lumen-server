"""Compact MCP annotations without changing the callable argument contract."""

from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from server import assistant_tools, native_tools


def test_title_argument_and_literal_values_survive_annotation_removal():
    schema = {
        "title": "Create a note",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string", "minLength": 1},
            "settings": {
                "title": "Settings",
                "type": "object",
                "default": {"title": "Saved title"},
                "const": {"title": "Saved title"},
                "examples": [{"title": "Example title"}],
            },
        },
        "required": ["title"],
        "additionalProperties": False,
        "$defs": {"Label": {"title": "Label", "enum": [{"title": "Literal"}]}},
    }
    original = deepcopy(schema)
    compact = native_tools._tool_schema(schema)
    assert schema == original
    assert "title" not in compact and "title" in compact["properties"]
    assert compact["properties"]["title"] == {"type": "string", "minLength": 1}
    assert compact["properties"]["settings"]["default"] == {"title": "Saved title"}
    assert compact["properties"]["settings"]["const"] == {"title": "Saved title"}
    assert compact["properties"]["settings"]["examples"] == [{"title": "Example title"}]
    assert compact["$defs"]["Label"]["enum"] == [{"title": "Literal"}]
    for payload in [{"title": "Note"}, {"title": ""}, {}, {"title": "Note", "extra": True}]:
        assert Draft202012Validator(schema).is_valid(payload) == Draft202012Validator(compact).is_valid(payload)


@pytest.mark.parametrize("name", sorted(assistant_tools.TOOLS))
def test_all_existing_tools_keep_properties_and_validation(name):
    schema = assistant_tools.TOOLS[name]["model"].model_json_schema()
    compact = native_tools._tool_schema(schema)
    assert compact.get("properties") is not None
    assert compact["properties"].keys() == schema["properties"].keys()
    assert compact.get("required") == schema.get("required")
    assert compact.get("additionalProperties") == schema.get("additionalProperties")
    Draft202012Validator.check_schema(compact)
    for payload in [{}, {"id": "not-an-id"}, {"title": "Synthetic", "body": "Text"}]:
        assert Draft202012Validator(schema).is_valid(payload) == Draft202012Validator(compact).is_valid(payload)
