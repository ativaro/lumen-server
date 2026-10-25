"""An ordinary migration must never retire an existing source or app implicitly."""
from pathlib import Path
from uuid import uuid4
import psycopg
import pytest
from test_ownership_migrations import legacy_database,seed_legacy,cutover


@pytest.mark.parametrize('kind',['source','app','metadata'])
def test_cut_refuses_existing_data_and_rolls_back_new_schema(legacy_database,kind):
    db=legacy_database
    with db.transaction():
        seeded=seed_legacy(db)
        cutover(db)
        directory=Path(__file__).parents[1]/'server'/'migrations'
        for source in sorted(directory.glob('*.sql')):
            if '160'<=source.name<'162':db.execute(source.read_text())
        identity=uuid4()
        db.execute("INSERT INTO code_library(id,owner_id,kind,title) VALUES(%s,%s,%s,'Existing fixture')",
            (identity,seeded.owner,'app' if kind=='app' else 'code'))
        if kind=='metadata':db.execute("UPDATE code_library SET definition='{\"verification\":\"python\"}' WHERE id=%s",(identity,))
        if kind=='source':db.execute("INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,'{}')",(identity,seeded.owner))
        with pytest.raises(psycopg.errors.RaiseException,match='approved legacy data'):
            with db.transaction():db.execute((directory/'162_code_native_projects.sql').read_text())
        assert db.execute('SELECT title FROM code_library WHERE id=%s',(identity,)).fetchone()[0]=='Existing fixture'
        assert db.execute("SELECT to_regclass('code_native_projects')").fetchone()[0] is None
        if kind=='source':assert db.execute('SELECT count(*) FROM code_project_repos WHERE entry_id=%s',(identity,)).fetchone()[0]==1
