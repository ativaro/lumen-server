"""Drive the one native clock (routines and block triggers) like the worker timer does."""
from time import monotonic, sleep
import native_worker


def tick(now=None, rested=True):
    """One worker tick; waits for the slow mail/calendar reads it started beside the clock."""
    from native_tool import _run
    queued = native_worker.routine_tick(now, rested)
    deadline = monotonic() + 15
    while _run('routines', {'operation': 'polls'}, mode='routine-jobs')['polling']:
        assert monotonic() < deadline, 'slow source reads did not finish'
        sleep(.05)
    return queued
