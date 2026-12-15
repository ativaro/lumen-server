import json

import pytest

from test_auth import account

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_a_flow_without_block_version_is_refused_and_creates_no_routine():
    a,_=account()
    old=dict(trigger='interval',minutes=15,watch='',cron='0 9 * * *',timezone='Europe/Zurich',steps=[{'title':'Prüfen','prompt':'Fasse offene Punkte zusammen'}],condition='changed',outputs=['notify'],source_ids=[],service_ids=[])
    response=a.post('/api/code-library',json=dict(kind='automation',title='Ablauf',definition={'flow':json.dumps(old)}))
    assert response.status_code==422,response.text
    assert a.get('/api/routines').json()==[]


def test_retired_example_documents_are_not_exposed():
    a,_=account()
    for key in ('compare','packing','budget'):
        response=a.get('/api/code-library/example-'+key+'/document')
        assert response.status_code==404,response.text
