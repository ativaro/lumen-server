import os
import pytest
from server.container_install import prepare, read, setup_link


@pytest.fixture(autouse=True)
def ownership(monkeypatch):
    monkeypatch.setattr("server.container_install.own", lambda *_: None)


def test_prepare_preserves_keys_and_existing_data_on_repeated_start(tmp_path):
    state = tmp_path / "instance"
    state.mkdir()
    options = dict(
        origin="https://localhost:18449",
        bind="127.0.0.1",
        name="lumen-fresh",
        uid=os.getuid(),
        gid=os.getgid(),
    )
    first = prepare(state, **options)
    secret = (state / ".env").read_bytes()
    assert (state / ".env").stat().st_mode & 0o777 == 0o600
    assert first["origin"] == options["origin"]
    for name in ('code-projects','code-runtime'):
        assert (state/'app'/name).is_dir()
        assert (state/'app'/name).stat().st_mode&0o777==0o700
    (state / "app/retained").write_text("keep")
    assert prepare(state, **options) == first
    assert (state / ".env").read_bytes() == secret and (state / "app/retained").read_text() == "keep"
    assert "LUMEN_SETUP_TOKEN=" in secret.decode()
    assert setup_link(state).startswith(options["origin"] + "/#setup=")
    assert read(state)["name"] == "lumen-fresh"
    with pytest.raises(ValueError, match="bereits"):
        prepare(state, **{**options, "origin": "https://other.example"})
    assert (state / ".env").read_bytes() == secret


def test_local_http_needs_no_certificate_and_uses_http_cookie(tmp_path):
    import json

    prepare(tmp_path, origin='http://localhost:18080', bind='127.0.0.1',
            name='lumen-local', uid=os.getuid(), gid=os.getgid())
    env = dict(line.split('=', 1) for line in (tmp_path / '.env').read_text().splitlines())
    assert json.loads(env['LUMEN_COOKIE_SECURE']) == 'false'
    assert json.loads(env['LUMEN_PORT']) == '18080'
    original = (tmp_path / '.env').read_bytes()
    from server.container_install import check
    check(tmp_path, str(tmp_path))
    assert (tmp_path / '.env').read_bytes() == original


@pytest.mark.parametrize('origin,bind', [('http://example.org', '127.0.0.1'),
                                         ('http://localhost:18080', '0.0.0.0'),
                                         ('http://127.0.0.1:18080', '192.168.1.2')])
def test_http_never_opens_an_unencrypted_remote_listener(tmp_path, origin, bind):
    with pytest.raises(ValueError, match='HTTP'):
        prepare(tmp_path, origin=origin, bind=bind, name='lumen',
                uid=os.getuid(), gid=os.getgid())
    assert not list(tmp_path.iterdir())


def test_existing_https_configuration_does_not_gain_new_environment_keys(tmp_path):
    prepare(tmp_path, origin='https://localhost:18443', bind='127.0.0.1',
            name='lumen', uid=os.getuid(), gid=os.getgid())
    assert 'LUMEN_COOKIE_SECURE' not in (tmp_path / '.env').read_text()


def test_readiness_requires_the_actual_lumen_page(monkeypatch):
    from contextlib import contextmanager
    from server.container_install import probe

    class Client:
        @contextmanager
        def open(self, *_args, **_kwargs):
            yield self

        status = 200
        body = b'<div id="root"></div>'

        def read(self, _limit):
            return self.body

    client = Client()
    monkeypatch.setattr('server.container_install.build_opener', lambda *_: client)
    monkeypatch.setattr('server.container_install.time.sleep', lambda _: None)
    probe('http://localhost:18080')
    client.body = b'An unrelated service'
    with pytest.raises(ValueError, match='Weboberfläche'):
        probe('http://localhost:18080')


@pytest.mark.parametrize(
    "origin",
    [
        "http://example.org",
        "https://host/path",
        "https://user:pw@host",
        "https://host/#x",
        "https://host\nBAD=x",
        "https://host?x=1",
    ],
)
def test_prepare_rejects_unsafe_origin_without_writing(tmp_path, origin):
    with pytest.raises(ValueError):
        prepare(tmp_path, origin=origin, bind="127.0.0.1", name="lumen", uid=os.getuid(), gid=os.getgid())
    assert not (tmp_path / ".env").exists()


def test_prepare_rejects_foreign_or_linked_state(tmp_path):
    (tmp_path / "foreign").write_text("keep")
    with pytest.raises(ValueError):
        prepare(
            tmp_path,
            origin="https://localhost:18449",
            bind="127.0.0.1",
            name="lumen",
            uid=os.getuid(),
            gid=os.getgid(),
        )
    (tmp_path / "foreign").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "instance"
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        prepare(
            link,
            origin="https://localhost:18449",
            bind="127.0.0.1",
            name="lumen",
            uid=os.getuid(),
            gid=os.getgid(),
        )
    assert not (outside / ".env").exists()


def test_derived_config_recovers_but_changed_or_moved_state_fails(tmp_path):
    from server.container_install import check

    options = dict(
        origin="https://localhost:18449", bind="127.0.0.1", name="lumen", uid=os.getuid(), gid=os.getgid()
    )
    prepare(tmp_path, **options)
    expected = (tmp_path / ".env").read_bytes()
    (tmp_path / ".env").unlink()
    check(tmp_path, str(tmp_path))
    assert (tmp_path / ".env").read_bytes() == expected
    with pytest.raises(ValueError, match="verschoben"):
        check(tmp_path, str(tmp_path / "copy"))
    (tmp_path / ".env").write_bytes(expected + b"CHANGED=1\n")
    with pytest.raises(ValueError, match="geändert"):
        check(tmp_path, str(tmp_path))


def test_internal_network_avoids_docker_and_host_routes(monkeypatch):
    from server.container_install import proxy_network

    monkeypatch.setenv("LUMEN_USED_NETWORKS", "172.16.1.0/24\nfd00::/64")
    monkeypatch.setenv(
        "LUMEN_HOST_ROUTES",
        "Iface Destination Gateway Flags RefCnt Use Metric Mask\neth0 000210AC 00000000 0001 0 0 0 00FFFFFF",
    )
    choices = iter([0, 1, 0, 2, 1, 3])
    monkeypatch.setattr("server.container_install.secrets.randbelow", lambda _: next(choices))
    assert proxy_network() == "172.17.3.0/27"


def test_child_symlink_is_never_followed_on_restart(tmp_path):
    from server.container_install import check

    options = dict(
        origin="https://localhost:18449", bind="127.0.0.1", name="lumen", uid=os.getuid(), gid=os.getgid()
    )
    prepare(tmp_path, **options)
    (tmp_path / 'app/code-projects').rmdir()
    (tmp_path / 'app/code-runtime').rmdir()
    (tmp_path / "app").rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "app").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="Datenverzeichnis"):
        check(tmp_path, str(tmp_path))
    assert not list(outside.iterdir())


@pytest.mark.parametrize("corruption", [[], {"format": 1}, "not an object"])
def test_corrupt_private_metadata_fails_closed(tmp_path, corruption):
    import json
    from server.container_install import read

    marker = tmp_path / ".lumen-install.json"
    marker.write_text(json.dumps(corruption))
    marker.chmod(0o600)
    with pytest.raises(ValueError):
        read(tmp_path)


def test_all_compose_networks_have_disjoint_explicit_subnets(tmp_path):
    import ipaddress
    import json

    prepare(
        tmp_path,
        origin="https://localhost:18449",
        bind="127.0.0.1",
        name="lumen",
        uid=os.getuid(),
        gid=os.getgid(),
    )
    env = dict(line.split("=", 1) for line in (tmp_path / ".env").read_text().splitlines())
    networks = [
        ipaddress.ip_network(json.loads(env[key]))
        for key in ("LUMEN_PROXY_SUBNET", "LUMEN_PRIVATE_SUBNET", "LUMEN_OUTSIDE_SUBNET")
    ]
    assert len(networks) == 3
    assert all(a != b and not a.overlaps(b) for i, a in enumerate(networks) for b in networks[i + 1 :])
    assert ipaddress.ip_address(json.loads(env["LUMEN_PROXY_WEB"])) in networks[0]
