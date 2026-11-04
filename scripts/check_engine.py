"""Check pinned-engine metadata in a synthetic account; never start inference."""

from uuid import uuid4
from server.engine import engine, finish_setup, start_setup, catalogue_models
import httpx
import sys

identity = uuid4()
if not start_setup(identity):
    sys.exit("NOT VERIFIED: another model connection check is already running.")
try:
    verified = False
    url, password = engine(identity, candidate={})
    with httpx.Client(base_url=url, auth=("opencode", password), timeout=30) as client:
        response = client.get('/config/providers')
        response.raise_for_status()
        rows = catalogue_models(response.json())
        if not rows:
            sys.exit('NOT VERIFIED: no model metadata available.')
        verified = True
        print('PASS: pinned engine metadata;', len(rows), 'models. Inference was not tested.')
finally:
    finish_setup(identity)
