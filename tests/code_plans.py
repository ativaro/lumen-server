"""Synthetic saved Code plans (format version 3) for native Code-library tests."""
import json
from uuid import uuid4


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def node(kind, value='', title='Synthetic'):
    return dict(id=uuid4().hex, kind=kind, title=title,
                config=encoded(value) if isinstance(value, dict) else value)


def plan(source=None, *actions):
    return dict(version=3, nodes=[node('manual', source or {'kind': 'text', 'text': ''}),
                                 *(actions or [node('notify')])])
