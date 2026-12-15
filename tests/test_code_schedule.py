from datetime import datetime,timedelta,timezone

import pytest

from test_auth import account

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_calendar_preview_names_the_single_run_and_none_for_manual():
    a,_=account();day=(datetime.now(timezone.utc)+timedelta(days=2)).date().isoformat()
    clock=dict(kind='once',time='09:15',date=day,days=[0],month_day=1,minutes=60)
    preview=a.post('/api/code-library/clock-preview',json={'clock':clock,'timezone':'Europe/Zurich'});assert preview.status_code==200,preview.text
    assert len(preview.json()['next_runs'])==1 and preview.json()['writes'] is False
    assert a.post('/api/code-library/clock-preview',json={'clock':{**clock,'kind':'manual'},'timezone':'Europe/Zurich'}).json()['next_runs']==[]
    assert a.post('/api/code-library/clock-preview',json={'clock':clock,'timezone':'Not/AZone'}).status_code==422
