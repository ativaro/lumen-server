"""Internal capability derivation never passes the server key to project execution."""
from server import code_runtime_auth as auth


def test_prepare_preserves_private_files_and_exposes_only_separate_capability(tmp_path,monkeypatch):
    monkeypatch.delenv('LUMEN_CODE_RUNTIME_TOKEN',raising=False)
    monkeypatch.delenv('LUMEN_CODE_RUNTIME_TOKEN_FILE',raising=False)
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    monkeypatch.setenv('LUMEN_SECRET_KEY','synthetic-server-root-key')
    auth.prepare()
    first=auth.token()
    assert len(first)==64 and first!='synthetic-server-root-key'
    assert auth.path().stat().st_mode&0o777==0o600
    (tmp_path/'code-projects'/'retained').write_text('keep')
    auth.prepare()
    assert auth.token()==first and (tmp_path/'code-projects'/'retained').read_text()=='keep'
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN_FILE',str(auth.path()))
    monkeypatch.delenv('LUMEN_SECRET_KEY')
    assert auth.token()==first
