"""Create installation keys once; only the initialization container can call the API."""
import base64
import json
import os
from pathlib import Path
import secrets
import ssl
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

KEYS = ('LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN', 'LUMEN_DB_PASSWORD')


def ensure_secret(request, name, namespace, *, initialized):
    try:
        secret = request('GET')
    except HTTPError as error:
        if error.code != 404:
            raise
        error.close()
        if initialized:
            raise RuntimeError('Installation keys missing for existing data; restore the original Secret.') from None
        secret = {
            'apiVersion': 'v1', 'kind': 'Secret', 'type': 'Opaque',
            'metadata': {'name': name, 'namespace': namespace,
                         'annotations': {'helm.sh/resource-policy': 'keep',
                                         'argocd.argoproj.io/sync-options': 'Prune=false,Delete=false'}},
            'data': {key: base64.b64encode(secrets.token_urlsafe(48).encode()).decode()
                     for key in KEYS},
        }
        try:
            secret = request('POST', secret)
        except HTTPError as error:
            if error.code != 409:
                raise
            error.close()
            secret = request('GET')
    try:
        values = {key: base64.b64decode(secret['data'][key], validate=True).decode()
                  for key in KEYS}
        if any(not value or '\x00' in value for value in values.values()):
            raise ValueError()
        return values
    except (KeyError, ValueError, UnicodeError):
        raise RuntimeError('Installation Secret is incomplete or invalid; original keys were not changed.') from None


def bootstrap():
    name = os.environ['LUMEN_BOOTSTRAP_SECRET']
    namespace = os.environ['POD_NAMESPACE']
    host = os.environ['KUBERNETES_SERVICE_HOST']
    if ':' in host:
        host = '[' + host + ']'
    port = os.environ.get('KUBERNETES_SERVICE_PORT_HTTPS', '443')
    root = f'https://{host}:{port}/api/v1/namespaces/{quote(namespace, safe="")}/secrets'
    token_root = Path('/var/run/secrets/lumen')
    context = ssl.create_default_context(cafile=str(token_root / 'ca.crt'))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context))

    def request(method, body=None):
        url = root + ('/' + quote(name, safe='') if method == 'GET' else '')
        headers = {'Authorization': 'Bearer ' + (token_root / 'token').read_text().strip(),
                   'Content-Type': 'application/json'}
        data = json.dumps(body).encode() if body else None
        with opener.open(Request(url, data=data, headers=headers, method=method),
                         timeout=15) as response:
            return json.load(response)

    initialized = any(path.exists() and any(path.iterdir())
                      for path in (Path('/state/data'), Path('/state/keys')))
    values = ensure_secret(request, name, namespace, initialized=initialized)
    os.environ.update(values)
    os.environ['PGPASSWORD'] = values['LUMEN_DB_PASSWORD']
    Path('/state/keys').mkdir(mode=0o700, exist_ok=True)
    (Path('/state/keys') / '.credentials-initialized').touch(mode=0o600)
    print('Installation keys ready', flush=True)
