"""Project source selectors use native readers under the project and source grants."""
import pytest
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_api import rust_server as rust_server, auth
from test_projects import collection
from test_auth import account


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def test_project_source_options_match_existing_reads(imap_server,rust_server,monkeypatch,tmp_path):
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    path=f'/api/projects/{project}/watch/source-options'
    for kind in ('accounts','calendars','tasks','services','folders'):
        query={'kind':kind,'account_id':cfg['id']}
        expected=owner.get(path,params=query)
        actual=rust_server.get(path,headers=auth(owner),params=query)
        assert actual.status_code==expected.status_code==200,(kind,actual.text)
        assert actual.json()==expected.json(),kind
    foreign,_=account()
    assert rust_server.get(path,headers=auth(foreign),params={'kind':'accounts'}).status_code==404
    assert rust_server.get(path,headers=auth(owner),params={'kind':'folders'}).status_code==422
