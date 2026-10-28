"""Provider requests run beside Git on the approved SSH target; secrets stay there."""
import base64
import json
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def destination(remote):
    value = urlsplit(remote) if '://' in remote else urlsplit('ssh://' + remote.replace(':', '/', 1))
    if (value.scheme not in ('https', 'ssh') or not value.hostname or value.password or value.query or value.fragment
            or value.scheme == 'https' and value.username):
        raise ValueError('Bitte ein HTTPS- oder SSH-Repository ohne eingebettete Zugangsdaten verwenden.')
    path = value.path.strip('/').removesuffix('.git')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', path) or any(part in ('.', '..') for part in path.split('/')):
        raise ValueError('Die Repository-Adresse muss Eigentümer und Repository enthalten.')
    host = value.hostname
    authority = ('[' + host + ']') if ':' in host else host
    if value.scheme == 'https' and value.port:
        authority += ':' + str(value.port)
    return 'https://' + authority, path


def credentials(origin, repository):
    try:
        result = subprocess.run(['git', 'credential', 'fill'], input='url=' + origin + '/' + repository + '.git\n\n',
                                text=True, capture_output=True, timeout=20,
                                env=__import__('os').environ | {'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': '/bin/false'})
        fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        if result.returncode or not fields.get('username') or not fields.get('password'):
            raise ValueError()
        return 'Basic ' + base64.b64encode((fields['username'] + ':' + fields['password']).encode()).decode()
    except (ValueError, OSError, subprocess.TimeoutExpired):
        raise ValueError('Auf dem Buildrechner fehlt ein Git-API-Zugang. Richte dort einen Credential Helper für diesen Git-Server ein; keine Tokens in Projektdateien speichern.') from None


def request(url, authorization, method='GET', body=None):
    headers = {'Authorization': authorization, 'Accept': 'application/json', 'Content-Type': 'application/json'}
    if urlsplit(url).hostname == 'api.github.com':
        headers['X-GitHub-Api-Version'] = '2026-03-10'
    data = None if body is None else json.dumps(body).encode()
    try:
        with build_opener(NoRedirect).open(Request(url, data=data, headers=headers, method=method), timeout=25) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError('Git-Server-Antwort ist zu groß.')
            return json.loads(raw) if raw else None
    except HTTPError as error:
        raise ValueError('Git-Server hat die Anfrage abgewiesen (HTTP ' + str(error.code) + '). Prüfe den API-Zugang und die Repository-Rechte.') from None
    except (URLError, TimeoutError, OSError):
        message = 'Git-Server nicht erreichbar.' if method == 'GET' else 'Ausgang der PR-Erstellung unklar. Zuerst Pull Requests aktualisieren; nicht blind erneut erstellen.'
        raise ValueError(message) from None
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError('Git-Server lieferte keine gültige JSON-Antwort.') from None


def run(payload, git, before):
    provider = payload.get('provider', 'forgejo')
    if provider not in ('forgejo', 'github'):
        raise ValueError('Unbekannter Git-Anbieter.')
    origin, repository = destination(before.get('push_remote', ''))
    if before.get('credentials_in_url') or not before.get('head') or not before.get('branch'):
        raise ValueError('Bitte Repository und Arbeitsbranch zuerst prüfen.')
    base = payload.get('base', '').removeprefix('origin/')
    if not base or base == before['branch']:
        raise ValueError('Bitte einen anderen Zielbranch für den Pull Request wählen.')
    git('check-ref-format', '--branch', base)
    authorization = credentials(origin, repository)
    api_origin = 'https://api.github.com' if provider == 'github' and origin == 'https://github.com' else origin + ('/api/v3' if provider == 'github' else '/api/v1')
    api = api_origin + '/repos/' + repository

    def get(path, **params):
        return request(api + path + ('?' + urlencode(params) if params else ''), authorization)

    def pages(path, **params):
        rows = []
        for page in range(1, 6):
            batch = get(path, **params, page=page, **{'per_page' if provider == 'github' else 'limit':100})
            if not isinstance(batch, list):
                raise ValueError('Ungültige Pull-Request-Liste vom Git-Server.')
            rows.extend(batch)
            if len(batch) < 100:
                return rows
        raise ValueError('Zu viele Pull Requests oder Kommentare. Bitte die Auswahl am Git-Server eingrenzen.')

    matches = [row for row in pages('/pulls', state='all', **({'head':repository.split('/')[0] + ':' + before['branch'], 'base':base} if provider == 'github' else {})) if
               row.get('head', {}).get('ref') == before['branch'] and row.get('base', {}).get('ref') == base and
               row.get('head', {}).get('repo', {}).get('full_name', '').casefold() == repository.casefold()]
    matches.sort(key=lambda row: (row.get('state') == 'open', row.get('number', 0)), reverse=True)
    existing = next((row for row in matches if row.get('state') == 'open' or row.get('head', {}).get('sha') == before['head']), None)
    created = False
    if not existing and payload['operation'] == 'pr_create':
        if before['head'] != payload.get('expected_head') or before['dirty']:
            raise ValueError('Der geprüfte Commit wurde geändert. Bitte zuerst committen und pushen.')
        listing = git('ls-remote', '--heads', '--', before['push_remote'], 'refs/heads/' + before['branch'])
        if not listing or listing.split()[0] != before['head']:
            raise ValueError('Der Arbeitsbranch ist noch nicht mit diesem Commit am Git-Server.')
        if not payload.get('title', '').strip():
            raise ValueError('Bitte einen Pull-Request-Titel angeben.')
        existing = request(api + '/pulls', authorization, 'POST',
                           dict(head=before['branch'], base=base, title=payload['title'].strip(), body=payload.get('body', '')))
        created = True
    if not existing:
        return {**before, 'pull_request': None}
    number = existing.get('number')
    url = existing.get('html_url', '')
    if not isinstance(number, int) or number < 1 or not url.startswith(origin + '/' + repository + ('/pull/' if provider == 'github' else '/pulls/')):
        raise ValueError('Ungültiger Pull-Request-Verweis vom Git-Server.')
    comments = pages('/issues/' + str(number) + '/comments')
    reviews = pages('/pulls/' + str(number) + '/reviews')
    if provider == 'github':
        comments += pages('/pulls/' + str(number) + '/comments')
    else:
        for review in reviews:
            if isinstance(review.get('id'), int):
                comments += pages('/pulls/' + str(number) + '/reviews/' + str(review['id']) + '/comments')
    feedback = [dict(author=row.get('user', {}).get('login', ''), body=str(row.get('body', ''))[:12000],
                     state=row.get('state', 'comment'), path=row.get('path', ''), line=row.get('line', row.get('new_position'))) for row in comments + reviews]
    return {**before, 'pull_request': dict(number=number, url=url, state=existing.get('state', ''),
            title=existing.get('title', ''), head=existing.get('head', {}).get('sha', ''), base=base,
            created=created, feedback=feedback)}
