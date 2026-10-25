"""Old queued destinations must not silently fall back to the current account."""
from uuid import uuid4
import pytest
from pydantic import ValidationError
from server.content import Collection, Edit
from server.household import Entry
from server.knowledge_permissions import Permission
from server.note_collections_sync import Folders
from server.note_sync import Change
from server.sources import Source


@pytest.mark.parametrize('model,valid', [
    (Collection, dict(collection='Notes')),
    (Edit, dict(revision=1,title='Keep',body='Keep')),
    (Permission, dict(collection='Notes',allowed=True,revision=0)),
    (Folders, dict(before=[],after=['Notes'])),
    (Change, dict(revision=0,title='Keep',body='Keep')),
    (Source, dict(root_key='fixture')),
    (Entry, dict(id=uuid4(),title='Keep')),
])
@pytest.mark.parametrize('key', ['workspace', 'workspace_id', 'data_owner'])
def test_retired_or_internal_destination_is_rejected(model,valid,key):
    assert model(**valid)
    with pytest.raises(ValidationError) as caught:
        model(**valid, **{key:str(uuid4())})
    assert [(error['loc'],error['type']) for error in caught.value.errors()] == [((key,),'extra_forbidden')]
