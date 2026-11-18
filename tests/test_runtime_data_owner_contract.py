"""Runtime SQL of the native backend never reintroduces workspace containers or owner-list filters."""
from pathlib import Path
import re

import pytest

SOURCES = sorted((Path(__file__).resolve().parents[1] / 'rust/src').rglob('*.rs'))


@pytest.mark.parametrize('path', SOURCES, ids=lambda path: path.name)
def test_runtime_sql_cannot_reintroduce_workspace_or_membership_tables(path):
    text = path.read_text()
    assert not re.search(r'\b(?:FROM|JOIN|INTO|UPDATE)\s+(?:public\.)?(?:workspaces|memberships)\b', text, re.I)
    assert not re.search(r'data_owner\s*=\s*ANY\(\$\d+::uuid\[\]', text, re.I)
    # PostgreSQL 18.3 frees a composite argument's key names when a later argument's detoast
    # processes a catalog cache reset (seen as {"\u0000…": …} under concurrent DDL); a composite
    # is converted in its own expression, to_jsonb(data_owner), before jsonb_build_object runs.
    assert not re.search(r"json_?b?_build_object\([^;]*'[a-z_]+', *(?:[a-z_]+\.)?data_owner *[,)]", text)
