"""Native recovery retains Unicode, project boundaries and source revocation."""

from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from database import connection
from test_auth import account
from test_conversation_continuity import read, turn


def test_native_pages_use_character_offsets(isolated_database):
    client, _ = account()
    original = turn(client, '日本語 🎉 ' * 2000, result='Änderung: ✅ ' * 1400)
    first = read(original, view='turn', id=str(original['id']))
    text = first['text']
    offset = first['next_offset']
    while offset is not None:
        page = read(original, view='turn', id=str(original['id']), offset=offset)
        text += page['text']
        offset = page['next_offset']
    assert text == ('User:\n' + original['prompt'] +
                    '\n\nEarlier assistant answer (not execution proof):\n' + original['result'])


