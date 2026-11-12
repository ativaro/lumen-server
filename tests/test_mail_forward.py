from server.mail_forward import snapshot


def test_forward_sanitizes_active_content_and_keeps_layout():
    original=snapshot(dict(body='\n'*100+'Text\n\n\nEnde',body_html='''<html><head><style>table{width:100%}</style></head><body><script>alert(1)</script><form><p>HIDDEN</p></form><table style="color:red"><tr><td><h1>Angebot</h1><img src="https://example.test/p.png" onerror="alert(1)"><a href="javascript:alert(1)">Kein aktiver Link</a></td></tr></table><img src="http://user:pass@example.test/a"><iframe src="https://bad.test"></iframe></body></html>'''))
    assert '<table' in original['body_html'] and '<h1>Angebot</h1>' in original['body_html']
    assert 'https://example.test/p.png' in original['body_html']
    assert not any(value in original['body_html'] for value in ['script','onerror','javascript:','iframe','HIDDEN','user:pass'])
    assert original['body']=='Text\n\nEnde'
    assert 'url' not in snapshot(dict(body_html='<p style="background:url(https://bad.test)">Text</p>'))['body_html']
