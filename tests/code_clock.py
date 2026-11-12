"""Drive the one native clock (routines and block triggers) like the worker timer does."""
from time import monotonic, sleep


def tick(now=None):
    """One worker tick; waits for the slow mail/calendar reads it started beside the clock."""
    from server import routines
    from server.rust_tools import _run
    queued = routines.tick(now)
    deadline = monotonic() + 15
    while _run('routines', {'operation': 'polls'}, mode='routine-jobs')['polling']:
        assert monotonic() < deadline, 'slow source reads did not finish'
        sleep(.05)
    return queued
