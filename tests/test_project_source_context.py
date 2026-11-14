"""Explicit source selection never grants access through project membership."""

from rust_tool_fixture import document_invoke
from database import DataOwner
from io import BytesIO
import hashlib
from uuid import UUID, uuid4
import zipfile

import pytest
from fastapi import HTTPException

from database import connection
from file_fixtures import immutable_file
from test_project_collections import account, create


def office(parts):
    buffer=BytesIO()
    with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,value in parts.items(): archive.writestr(name,value)
    return buffer.getvalue()




def test_nontext_source_is_usable_but_metadata_never_claims_content(isolated_database, monkeypatch, tmp_path):
    import wave
    client, user = account(); other, _ = account()
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    stream = BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * 50240)
    for name, data, mime in [('Meeting.wav', stream.getvalue(), 'audio/wav'),
                             ('unknown.bin', b'\0binary fixture', 'application/octet-stream'),
                             ('malformed.wav', b'not a WAV', 'audio/wav')]:
        file = immutable_file(uuid4(), DataOwner(user['id']), user, name, data, mime)
        ref = dict(id=str(file['id']), kind='file', revision=file['version'], mode='reference')
        capability = client.post('/api/context/capability', json=ref)
        assert capability.status_code == 200 and capability.json()['inspectable']
        preview = client.post('/api/context/preview', json=ref)
        assert preview.status_code == 200, preview.text
        value = preview.json()
        assert value['content_status'] == 'metadata_only'
        assert value['metadata']['size'] == len(data)
        assert value['evidence']['metadata_only'] is True
        assert value['evidence']['sha256'] == hashlib.sha256(data).hexdigest()
        if name == 'Meeting.wav':
            assert value['coverage']['audio']['duration_seconds'] == 3.14
        if name == 'malformed.wav':
            assert value['inspection_error'] == 'parse_failed'
        assert other.post('/api/context/preview', json=ref).status_code in (403, 404)
        task = client.post('/api/tasks', json=dict(prompt='Explain this source', attachments=[ref],
                                                  idempotency_key=str(uuid4())))
        assert task.status_code == 200
        import tool_dispatch as assistant_tools
        with connection() as db:
            running = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                                 (task.json()['id'],)).fetchone()
        inspected = document_invoke(running, 'lumen_files_read', {'id':ref['id']}, uuid4())
        assert inspected['content_status'] == 'metadata_only'
        project = create(client)
        root = '/api/project-collections/'+project['id']
        assert client.post(root+'/links',json=dict(revision=1,kind='file',resource_id=ref['id'])).status_code == 200
        candidates = client.get(root+'/question-sources').json()
        assert next(item for item in candidates['items'] if item['id']==ref['id'])['eligible']
        question = client.post(root+'/questions',json=dict(request_id=str(uuid4()),
            revision=candidates['project']['revision'], question='Explain this source', project_chat=True,
            sources=[{key:ref[key] for key in ('id','kind','revision')}]))
        assert question.status_code == 200, question.text
        with connection() as db:
            project_task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                                     (question.json()['task']['id'],)).fetchone()
        result = assistant_tools.invoke(project_task, 'lumen_project_source_read',
                                        {key:ref[key] for key in ('id','kind','revision')}, uuid4())
        assert result['content_status'] == 'metadata_only'
        with connection() as db:
            db.execute('UPDATE files SET trashed=true WHERE id=%s', (file['id'],))
        assert client.post('/api/context/preview', json=ref).status_code in (403, 404, 409)




def test_project_question_selects_task_not_conversation_id_without_private_history_grant(isolated_database):
    owner,user=account();reader,person=account();project=create(owner)
    first=owner.post('/api/tasks',json={'prompt':'Earlier turn','idempotency_key':str(uuid4())}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed',result='Earlier answer' WHERE id=%s",(first['id'],))
    response=owner.post('/api/tasks',json={'prompt':'Private turn','parent_id':first['id'],'idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    task=response.json()
    with connection() as db:
        source=db.execute("UPDATE tasks SET state='completed',result='Private earlier answer' WHERE id=%s RETURNING *",(task['id'],)).fetchone()
    root='/api/project-collections/'+project['id']
    linked=owner.post(root+'/links',json=dict(revision=project['revision'],kind='conversation',resource_id=str(source['conversation_id'])))
    assert linked.status_code==200,linked.text
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    selected=owner.get(root+'/question-sources').json()
    ref=next(item for item in selected['items'] if item['kind']=='conversation' and item.get('eligible') and item['id']==str(source['id']))
    assert ref['id']==str(source['id']) and ref['id']!=str(source['conversation_id'])
    request=dict(request_id=str(uuid4()),revision=selected['project']['revision'],question='Use the previous analysis',sources=[{key:ref[key] for key in ('id','kind','revision')}])
    response=owner.post(root+'/questions',json=request)
    assert response.status_code==200,response.text
    replay=owner.post(root+'/questions',json=request)
    assert replay.status_code==200 and replay.json()['task']['id']==response.json()['task']['id']
    assert all(not item.get('eligible') for item in reader.get(root+'/question-sources').json()['items'])
    denied=reader.post('/api/context/preview',json=dict(id=ref['id'],kind='conversation',revision=ref['revision'],mode='reference'))
    assert denied.status_code==404






def test_mobile_turn_sources_need_tasks_not_drive_and_reject_changed_source(isolated_database):
    from test_mobile_scopes import paired_mobile
    from test_mobile_audio import scopes
    owner,user,mobile,identity=paired_mobile()
    source=owner.post('/api/tasks',json=dict(prompt='Earlier question',idempotency_key=str(uuid4()))).json()
    with connection() as db:
        row=db.execute("UPDATE tasks SET state='completed',result='Earlier analysis' WHERE id=%s RETURNING *",(source['id'],)).fetchone()
    scopes(owner,identity,['tasks'])
    ref=dict(id=str(row['id']),kind='conversation',revision=row['context_revision'],mode='reference')
    response=mobile.post('/api/tasks',json=dict(prompt='Use the selected analysis',idempotency_key=str(uuid4()),attachments=[ref]))
    assert response.status_code==200,response.text
    assert response.json()['attachments'][0]['evidence']['previous_ai_analysis']
    with connection() as db:db.execute("UPDATE tasks SET result='Changed' WHERE id=%s",(row['id'],))
    response=mobile.post('/api/tasks',json=dict(prompt='Reject stale analysis',idempotency_key=str(uuid4()),attachments=[ref]))
    assert response.status_code==409,response.text
