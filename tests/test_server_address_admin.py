"""Only a browser administrator can edit the list. A main address has to be open here."""
from urllib.parse import urlsplit

import pytest
from psycopg.errors import InsufficientPrivilege

from database import connection, origin
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_service_origins import administrator

PATH = '/api/server-addresses'
SECOND = 'https://lumen.example'
IP = 'http://192.0.2.20:18443'


def post(api, who, action, address, here=None, **override):
    here = here or origin()
    headers = {**auth(who), 'Origin': here, 'Host': urlsplit(here).netloc, **override}
    return api.post(PATH, json=dict(action=action, address=address), headers=headers)


def test_browser_admin_only(isolated_database, rust_server):
    admin, boss = administrator()
    member, user = account()
    assert rust_server.get(PATH, headers=auth(member)).status_code == 403
    assert post(rust_server, member, 'add', SECOND).status_code == 403
    assert post(rust_server, admin, 'add', SECOND, **{'X-Lumen-CSRF': 'bad'}).status_code == 403
    assert post(rust_server, admin, 'add', SECOND, 'http://foreign.invalid').status_code == 403
    reply = post(rust_server, admin, 'add', SECOND)
    assert reply.status_code == 200
    assert reply.json()['main'] == reply.json()['installation'] == origin()
    assert post(rust_server, member, 'main', SECOND, SECOND).status_code == 403
    assert post(rust_server, member, 'remove', SECOND).status_code == 403
    for person in (boss, user):
        with connection(person['id']) as db:
            row = db.execute('SELECT * FROM server_addresses').fetchone()
            assert str(row['created_by']) == str(boss['id']) and row['created'] and not row['main']
        for sql in ("DELETE FROM server_addresses", "UPDATE server_addresses SET main=true",
                    "INSERT INTO server_addresses(address) VALUES ('https://foreign.invalid')"):
            with pytest.raises(InsufficientPrivilege), connection(person['id']) as db:
                db.execute(sql)


def test_open_before_switching_and_keep_the_installation(isolated_database, rust_server):
    admin, _ = administrator()
    def edit(action, address, here=None, **extra):
        return post(rust_server, admin, action, address, here, **extra)

    assert edit('add', 'HTTPS://Lumen.Example:443').json()['addresses'] == [origin(), SECOND]
    assert edit('add', 'https://lumen.example/').status_code == 409
    assert edit('add', 'https://[2001:DB8:0::1]').json()['addresses'][-1] == 'https://[2001:db8::1]'
    assert edit('remove', 'https://[2001:db8::1]').status_code == 200
    assert edit('add', origin()).status_code == 409
    assert edit('main', SECOND).status_code == 409
    assert edit('main', SECOND, SECOND, Host='testserver').status_code == 403
    assert edit('remove', SECOND, SECOND).status_code == 409
    changed = edit('main', SECOND, SECOND).json()
    assert changed['main'] == SECOND
    assert changed['services_redirect'] == SECOND + '/api/services/mcp/oauth/callback'
    assert changed['inbox_redirect'] == SECOND + '/api/inbox/oauth/callback/microsoft'
    assert edit('remove', origin(), SECOND).status_code == 409
    restored = edit('remove', SECOND).json()
    assert restored['main'] == origin() and SECOND not in restored['addresses']
    assert edit('main', IP).status_code == 409
    assert edit('add', IP, IP).status_code == 200
    assert edit('main', IP, IP).json()['main'] == IP
    assert edit('main', origin()).json()['main'] == origin()
    assert edit('add', 'https://lumen.example/').status_code == 200
    assert rust_server.get(PATH, headers=auth(admin)).json()['main'] == origin()
    assert admin.post('/api/auth/logout', headers={'Origin': SECOND}).status_code == 200


def test_a_chosen_main_address_answers_the_question_after_a_restore(isolated_database, rust_server):
    admin, _ = administrator()
    administrator()

    def waiting():
        with connection() as db:
            return db.execute("SELECT count(*) n FROM notifications "
                              "WHERE source_key='server-restored:address' AND NOT resolved").fetchone()['n']

    def ask():
        with connection() as db:
            db.execute("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key) "
                       "SELECT id,ROW(id,NULL)::lumen_data_owner,'Bitte die Hauptadresse prüfen','','problem',"
                       "'server-restored:address' FROM users WHERE admin "
                       "ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET resolved=false")

    def edit(action, address, here=None):
        assert post(rust_server, admin, action, address, here).status_code == 200
        return waiting()

    other = 'https://other.example'
    edit('add', SECOND)
    edit('main', SECOND, SECOND)
    # What a restore leaves: a stored main address and the question, for every administrator.
    ask()
    assert edit('add', other) == 2
    # The main address belongs to the server, so choosing one answers all of them.
    assert edit('main', other, other) == 0
    ask()
    assert edit('remove', SECOND) == 2
    assert edit('remove', other) == 0


def test_reject_non_origins_and_preview_hosts(isolated_database, rust_server):
    admin, _ = administrator()
    rust_server.rust_env.update(LUMEN_CODE_PREVIEW_ORIGIN='https://preview.invalid')
    rust_server.rust_restart()
    for raw in ('foo', 'file://foo', 'https:///foo', 'https://u:p@foo', 'https://@foo', 'https://foo//',
                'https://foo/path', 'https://foo/..', 'https://foo?', 'https://foo#', 'https://foo:99999',
                'https://*.foo', 'https://%2a.foo', 'https://a b', 'https://a\\b', 'https://a\nb',
                'https://PREVIEW.invalid:8443', 'https://window.preview.invalid.', 'http://a.b.preview.invalid'):
        assert post(rust_server, admin, 'add', raw).status_code == 422, raw
    said = lambda raw, here=None: post(rust_server, admin, 'add', raw, here).json()['detail']
    assert said('ftp://foo') == 'Gib eine Adresse wie https://lumen.example.org ein, ohne Pfad und ohne Zugangsdaten.'
    assert said('https://preview.invalid') == \
        'Diese Adresse gehört zur Vorschau von Projekten. Nimm für Lumen einen anderen Namen.'
    assert rust_server.get(PATH, headers=auth(admin)).json()['addresses'] == [origin()]
    rust_server.rust_env.update(LUMEN_ORIGIN=SECOND)
    rust_server.rust_restart()
    assert said('http://foo', SECOND) == 'Lumen läuft hier über https. Die Adresse muss mit https:// beginnen.'


@pytest.mark.parametrize('installation', ['https://192.0.2.31:8123', 'https://[2001:db8::1]', origin()])
def test_only_one_ip_including_the_installation(isolated_database, rust_server, installation):
    admin, _ = administrator()
    rust_server.rust_env.update(LUMEN_ORIGIN=installation)
    rust_server.rust_restart()
    first = 'https://[2001:db8::10]:8443'
    if installation == origin():
        assert post(rust_server, admin, 'add', first).status_code == 200
    result = post(rust_server, admin, 'add', 'https://192.0.2.42', installation)
    assert result.status_code == 422
    assert result.json()['detail'] == 'Mehr als eine IP-Adresse geht nicht. Nimm für die weitere Adresse einen Namen.'
    assert post(rust_server, admin, 'add', SECOND, installation).status_code == 200
    if installation == origin():
        assert post(rust_server, admin, 'remove', first).status_code == 200
        assert post(rust_server, admin, 'add', IP).status_code == 200


@pytest.mark.parametrize('installation', ['https://192.0.2.31:8123', 'https://home.invalid'])
def test_only_admin_can_adopt_the_open_ip_and_replace_it(isolated_database, rust_server, installation):
    admin, boss = administrator()
    member, _ = account()
    rust_server.rust_env.update(LUMEN_ORIGIN=installation)
    rust_server.rust_restart()
    cert = '/api/internal/server-addresses/ip'
    first = 'https://[2001:db8::10]:8443'
    next_ip = 'https://192.0.2.42:8443'
    assert post(rust_server, admin, 'add', SECOND, installation).status_code == 200
    assert post(rust_server, member, 'main', first, first).status_code == 403
    assert post(rust_server, admin, 'main', first, installation).status_code == 409
    assert post(rust_server, admin, 'main', first, first, Host='home.invalid').status_code == 403
    assert post(rust_server, admin, 'main', first, first, **{'X-Lumen-CSRF': 'bad'}).status_code == 403
    assert rust_server.get(cert).text == ''
    result = post(rust_server, admin, 'main', first, first)
    assert result.status_code == 200
    adopted = result.json()
    assert adopted['main'] == first and adopted['addresses'] == [installation, SECOND, first]
    assert rust_server.get(cert).text == '2001:db8::10'
    assert post(rust_server, admin, 'add', next_ip, first).status_code == 422
    assert post(rust_server, member, 'main', next_ip, next_ip).status_code == 403
    assert rust_server.get(cert).text == '2001:db8::10'
    changed = post(rust_server, admin, 'main', next_ip, next_ip).json()
    assert changed['addresses'] == [installation, SECOND, next_ip] and changed['main'] == next_ip
    assert changed['inbox_redirect'].startswith(next_ip + '/') and changed['services_redirect'].startswith(next_ip + '/')
    with connection() as db:
        actor = db.execute('SELECT created_by FROM server_addresses WHERE main').fetchone()['created_by']
        assert str(actor) == str(boss['id'])
    assert rust_server.get(cert).text == '192.0.2.42'
    assert post(rust_server, admin, 'main', SECOND, SECOND).json()['main'] == SECOND
    fallback = '192.0.2.42' if installation == 'https://home.invalid' else ''
    assert rust_server.get(cert).text == fallback
    assert post(rust_server, admin, 'main', installation, installation).json()['main'] == installation
    assert rust_server.get(cert).text == fallback
    assert post(rust_server, admin, 'main', first, first).json()['addresses'] == [installation, SECOND, first]


def test_preview_zone_excludes_only_the_base_and_its_children(isolated_database, rust_server):
    admin, _ = administrator()
    rust_server.rust_env.update(LUMEN_CODE_PREVIEW_ORIGIN='https://preview.example.org:8443')
    rust_server.rust_restart()
    for name in ('https://preview.example.org', 'https://a.preview.example.org',
                 'http://a.b.PREVIEW.example.org.:8080'):
        assert post(rust_server, admin, 'add', name).status_code == 422
    for name in ('https://sign-in.example.org', 'https://example.org', 'https://otherexample.org'):
        assert post(rust_server, admin, 'add', name).status_code == 200
        assert post(rust_server, admin, 'main', name, name).json()['main'] == name
        assert rust_server.get('/api/internal/server-addresses/certificate',
                               params={'domain': urlsplit(name).hostname}).status_code == 204


@pytest.mark.parametrize('zone', ['https://lumen.example', 'https://example'])
def test_ineligible_main_is_ignored_and_removable(isolated_database, rust_server, zone):
    admin, _ = administrator()
    assert post(rust_server, admin, 'add', SECOND).status_code == 200
    assert post(rust_server, admin, 'main', SECOND, SECOND).status_code == 200
    rust_server.rust_env.update(LUMEN_CODE_PREVIEW_ORIGIN=zone)
    rust_server.rust_restart()
    page = rust_server.get(PATH, headers=auth(admin)).json()
    assert SECOND in page['addresses'] and page['main'] == origin()
    assert rust_server.get('/api/services/directory', headers=auth(admin)).json()['redirect'].startswith(origin() + '/')
    assert rust_server.get('/api/internal/server-addresses/certificate?domain=lumen.example').status_code == 403
    assert rust_server.post('/api/auth/logout', headers={**auth(admin), 'Origin': SECOND}).status_code == 403
    assert post(rust_server, admin, 'remove', SECOND).json()['addresses'] == [origin()]


def test_removal_after_switching_to_https(isolated_database, rust_server):
    admin, _ = administrator()
    assert post(rust_server, admin, 'add', IP).status_code == 200
    assert post(rust_server, admin, 'main', IP, IP).status_code == 200
    rust_server.rust_env.update(LUMEN_ORIGIN=SECOND)
    rust_server.rust_restart()
    assert post(rust_server, admin, 'remove', IP, SECOND).json()['main'] == SECOND
