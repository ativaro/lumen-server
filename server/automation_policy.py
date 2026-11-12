"""Admission and feedback protection for automatic work. No provider-specific rules."""
from contextlib import contextmanager
from contextvars import ContextVar


_origin = ContextVar('lumen_automatic_origin', default=())


def for_review(budget, routine, now):
    due = routine.get('next_review_at')
    if due and due <= now:
        return {**budget,'limit':budget['daily_limit'],'remaining':budget['priority_remaining'],
                'resumes_at':budget['priority_resumes_at']}
    return budget


@contextmanager
def originating(path):
    token = _origin.set(tuple(path))
    try:
        yield
    finally:
        _origin.reset(token)


def event_payload(payload):
    path = _origin.get()
    if path:
        return {**payload, 'automation_origin':list(path)}
    if 'automation_origin' in payload:
        return {key:value for key,value in payload.items() if key!='automation_origin'}
    return payload
