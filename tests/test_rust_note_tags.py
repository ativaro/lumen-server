"""Native tag drafts preserve original Markdown and the existing Unicode contract."""
import random
import json
import time

import pytest

from server.db import connection
from test_auth import account
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth


CASES = [
    '---\ntitle: "Genau so"\ncustom: [1, 2]\ntags: [Alt]\n---\n# Text\n`#literal`\n',
    '---\ncustom: "#alt"\ntags: [alt, alt/kind]\n---\n#alt #alt/kind `#alt`\n```\n#alt\n```\n',
    '---\ntags: [Projekt/Grün, OFFEN]\n---\n#offen #Straße',
    '# Titel\n`#code` [link](https://x/#fragment) \\#escaped\n~~~\n#fenced\n~~~\n#echt',
    '---\ntags:\n  - Japan/日本語\n  - privat\n---\n#123 #bad//tag',
    '---\ntags: [kaputt\n---\n#editierbar',
    '---\ntags: &shared [one]\ncopy: *shared\n---\nBody',
    '---\nvalue: &shared [one]\ntags: *shared\n---\nBody',
    '---\ntags: offen, privat\n---\n#offen',
    '---\ntags: [null, NULL, ~, true, 1.0, "null", "", "1,2"]\n---\n#Ⅻ #² #_ #/-/',
    '---\ntags: !!str null\n---\nBody',
    '---\ntags: [one]\ntags: [two]\n---\nBody',
    '---\n[one,two]\n---\nBody',
    '---\n{custom: yes}\n---\nBody',
    '---\n{tags: [alt], custom: yes}\n---\nBody',
    '---\ncustom: ä🙂\ntags: alt\n---\n#Alt #alt/kind',
    '---\ntags:\n  - alt\n  - two\ncustom: untouched\n---\n#alt',
    '---\ntags: |\n  alt\n\n---\n#alt',
    '---\ntags: [Ä]\n...\n#echt',
    '---\ntags: [Alt]\n---\nBody'.replace('\n', '\r\n'),
    '---\ninvalid\n#alt',
    '#İ #K #ẞ #a\u0308 #ä #\U00001c89 #\u200d #١٢٣ #Ⅻ #½ #零',
    '---\ntags: ["a\u0308", "İ", "Straße"]\n---\nBody',
    '---\ntags: &self [*self]\n---\nBody',
    '---\ntags: &same [one]\ncopy: &same [two]\n---\nBody',
    '---\ntags : |+\n\n  alt\n\n---\n#alt',
    '---\n? tags\n: >-\n  alt\n\n---\n#alt',
    '---\ntags: !!str |\n  alt\n\n---\n#alt',
    '---\n#comment\n---\n#alt',
]


@pytest.mark.parametrize('body', CASES)
def test_native_tag_drafts_match_source_preserving_contract(rust_server, body):
    owner, _ = account()
    route = '/api/note-drafts/tags'
    for action, tag in [('list', ''), ('add', '#NEU'), ('remove', 'alt')]:
        payload = {'body': body, 'action': action, 'tag': tag}
        expected = owner.post(route, json=payload)
        actual = rust_server.post(route, headers=auth(owner), json=payload)
        assert actual.status_code == expected.status_code, (body, actual.text, expected.text)
        if expected.status_code == 200:
            assert actual.json() == expected.json(), (body, action)


def test_native_tag_markdown_mask_randomized_and_limits(rust_server):
    owner, _ = account()
    route = '/api/note-drafts/tags'
    rng = random.Random(5181)
    atoms = ['`', '``', '```', '````', '\n', ' ', '#a', '#A/kind', '#Straße', '\\#b', '~~~', '](#link)', '𐐀', 'ä', '\r\n', '    ']
    for _ in range(120):
        payload = {'body': ''.join(rng.choices(atoms, k=40)), 'action': 'remove', 'tag': 'a'}
        expected = owner.post(route, json=payload)
        actual = rust_server.post(route, headers=auth(owner), json=payload)
        assert actual.status_code == expected.status_code
        if expected.status_code == 200:
            assert actual.json() == expected.json(), payload
    for payload in [{'body':'x'*200001,'action':'list'}, {'body':'text','action':'add','tag':'bad//tag'}, {'body':'text','action':'invalid'}, {'body':'text','action':'add','tag':'9'*201}]:
        assert rust_server.post(route, headers=auth(owner), json=payload).status_code == 422


def test_native_tag_drafts_session_scope_and_no_write(rust_server):
    owner, user, device, _, desktop, _, _ = connect()
    route = '/api/note-drafts/tags'
    payload = {'body': 'Original', 'action':'add', 'tag':'Plan'}
    assert rust_server.post(route, json=payload).status_code == 403
    assert rust_server.post(route, headers={**auth(desktop),'X-Lumen-CSRF':'wrong'}, json=payload).status_code == 403
    assert rust_server.post(route, headers=auth(desktop), json=payload).json() == owner.post(route, json=payload).json()
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM documents WHERE data_owner=%s', (user['data_owner'],)).fetchone()['n'] == 0
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert rust_server.post(route, headers=auth(desktop), json=payload).status_code == desktop.post(route, json=payload).status_code == 401


def test_native_tag_maximum_bodies_have_bounded_work(rust_server, record_testsuite_property):
    owner, _ = account()
    route = '/api/note-drafts/tags'
    samples = []
    for name, body, action, expected in [
        ('many-removals', '#a '*60000, 'remove', ' '*60000),
        ('unclosed-links', ']('*99000+'#a', 'list', ']('*99000+'#a'),
        ('large-unicode', '🙂'*199990+' #a', 'list', '🙂'*199990+' #a'),
    ]:
        started = time.monotonic()
        response = rust_server.post(route, headers=auth(owner), json={'body':body,'action':action,'tag':'a'})
        seconds = time.monotonic()-started
        assert response.status_code == 200
        assert response.json()['body'] == expected
        assert response.json()['tags'] == ([] if action == 'remove' else ['a'])
        assert seconds < 1.0, (name, seconds)
        samples.append({'case':name,'characters':len(body),'seconds':seconds})
    record_testsuite_property('native_tag_maximum_body_local', json.dumps(samples))
    metadata = '---\ncustom: '+('ä'*65536)+'\ntags: [a]\n---\n#body'
    assert rust_server.post(route, headers=auth(owner), json={'body':metadata,'action':'list'}).json()['tags'] == ['body']
    assert rust_server.post(route, headers=auth(owner), json={'body':metadata,'action':'add','tag':'b'}).status_code == 422
