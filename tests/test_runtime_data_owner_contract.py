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
