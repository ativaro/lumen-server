from server.data_ownership import DataOwner
"""Actor object access is not a device grant for project materials."""
from uuid import uuid4
import pytest
from server.db import connection
from server.files import immutable_file
from test_auth import account
from test_project_collections import create
from test_projects import create as item
from test_project_sync import paired


@pytest.mark.parametrize('kind,area',[('note','notes'),('file','drive'),('photo','photos'),('conversation','tasks')])
def test_native_project_material_needs_its_source_area_without_copying_or_remapping(isolated_database,monkeypatch,tmp_path,kind,area):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();project=create(owner);initiative=item(owner,project['id'],project['id'],'Plan')
    if kind=='note':
        source=owner.post('/api/documents',json=dict(title='Own note',body='Device must still request Notes',ai_allowed=True)).json()
        ref=dict(id=source['id'],kind=kind,revision=source['revision'],mode='reference')
    elif kind=='conversation':
        source=owner.post('/api/tasks',json=dict(prompt='Original question',idempotency_key=str(uuid4()))).json()
        with connection() as db:row=db.execute("UPDATE tasks SET state='completed',result='Previous analysis' WHERE id=%s RETURNING context_revision",(source['id'],)).fetchone()
        ref=dict(id=source['id'],kind=kind,revision=row['context_revision'],mode='reference')
    else:
        source=immutable_file(uuid4(),DataOwner(user['id']),user,'Photo.png' if kind=='photo' else 'Data.txt',b'Synthetic source', 'image/png' if kind=='photo' else 'text/plain')
        ref=dict(id=str(source['id']),kind=kind,revision=source['version'],mode='reference')
    native,device=paired(owner,['projects'])
    path='/bridge/projects/'+project['id']+'/items/'+initiative['id']
    body=dict(revision=initiative['revision'],title=initiative['title'],attachments=[ref])
    denied=native.post(path,json=body)
    assert denied.status_code==403,denied.text
    stored=next(row for row in owner.get('/api/projects/'+project['id']).json()['items'] if row['id']==initiative['id'])
    assert stored['revision']==initiative['revision'] and stored['attachments']==[]
    owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=['projects',area])).raise_for_status()
    saved=native.post(path,json=body)
    assert saved.status_code==200,saved.text
    attachment=saved.json()['attachments'][0]
    assert all(attachment[key]==ref[key] for key in ('id','kind','revision','mode'))
    assert attachment['available'] is True
    assert 'text' not in attachment and 'workspace_id' not in attachment
