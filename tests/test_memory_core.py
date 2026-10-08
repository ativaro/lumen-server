from dataclasses import replace
import pytest
from server.memory_core import Entry, search, context


def entry(id='a', **kw):
    return Entry(id, kw.pop('title', 'Datenbank'), kw.pop('text', 'PostgreSQL auf dem Server'),
                 '1', kw.pop('boundary', 'alice'), **{'allowed': True, **kw})


def test_boundaries_corrections_and_denials_precede_ranking():
    old = entry('old')
    new = entry('new', supersedes='old', correction=True)
    denied = [entry('foreign', boundary='bob'), entry('revoked', allowed=False),
              entry('project', project='other'), entry('deleted', status='forgotten'),
              entry('pending', status='proposed'), entry('conflict', status='conflict')]
    assert search([old, new, *denied], 'PostgreSQL', boundary='alice') == [new]
    assert not search(denied, 'PostgreSQL', boundary='alice')


def test_unicode_exact_search_no_language_gate_or_implicit_dump():
    for text in ('数据库备份', 'データベース', 'نسخة احتياطية', 'резервная копия', 'PostgreSQL-17'):
        row = entry(text=text)
        assert search([row], text, boundary='alice') == [row]
    assert search([entry(text='数据库备份')], '备份', boundary='alice')
    assert not search([entry()], '', boundary='alice')
    assert search([entry()], '', boundary='alice', browse=True)
    assert not search([entry()], 'unrelated-ZYX', boundary='alice')


def test_identity_and_context_budget():
    with pytest.raises(ValueError):
        search([entry(), entry()], 'Datenbank', boundary='alice')
    with pytest.raises(ValueError):
        replace(entry(), revision='')
    rows = search([entry(), entry('b', text='different')], 'Datenbank', boundary='alice')
    payload = context(rows, budget=40)
    assert len(payload['context']) <= 40
    assert payload['sources'][0]['id'] == rows[0].id
    assert payload['sources'][0]['revision'] == '1'


def test_semantic_scores_cannot_grant_access_or_revive_old_revisions():
    a = entry('a', text='I like concise answers')
    denied = entry('denied', allowed=False)
    scores = {('a', '1'): .7, ('denied', '1'): .99}
    assert search([a, denied], 'kurz antworten', boundary='alice', semantic=scores) == [a]
    assert not search([replace(a, revision='2'), denied], 'kurz antworten', boundary='alice', semantic=scores)
    assert not search([a], '', boundary='alice', semantic=scores)
    for value in (float('nan'), float('inf'), .1):
        assert not search([a], 'kurz antworten', boundary='alice', semantic={('a', '1'): value})


def test_shared_file_is_byte_identical_when_desktop_checkout_is_available():
    from pathlib import Path
    source = Path(__file__).parents[1] / 'server'
    desktop = Path(__file__).parents[2] / 'lumen-search-qml/files'
    if not desktop.exists():
        pytest.skip('Separate desktop checkout unavailable; release verifies packaged hash')
    for name in ('memory_core.py','memory_embedding.py','memory_index.py','memory_local.py'):
        assert (source/name).read_bytes() == (desktop/name).read_bytes(),name
