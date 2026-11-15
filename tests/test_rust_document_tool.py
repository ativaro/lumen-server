"""Live receipt-bound document tools and real current/copy source authority."""
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from test_auth import account
from test_reader_office import documents
from document_fixtures import pdf
from rust_tool_fixture import running, receipt
from rust_tool_fixture import drive_tools as drive_tools
from rust_tool_fixture import document_barrier as document_barrier
from database import connection
from file_fixtures import immutable_file
import native_tool as rust_tools

pytestmark = pytest.mark.usefixtures('drive_tools')


def invoke(task, name, arguments):
    """Use the shipped isolated mode with a persisted receipt, without a debug dispatcher."""
    # The dispatcher canonicalizes UUID arguments before building the child's attachment.
    arguments = {**arguments, 'id': str(UUID(arguments['id']))}
    return rust_tools.execute(task, name, arguments, receipt(task, name, arguments))


@pytest.mark.parametrize('format', ['docx','xlsx','pptx','odt','ods','odp','pdf','txt'])
def test_real_document_tool_uses_the_shared_decoder(isolated_database, format):
    owner, user = account()
    raw = pdf() if format=='pdf' else b'Actual source text' if format=='txt' else documents()[format]
    row=immutable_file(uuid4(),user['data_owner'],user,'Actual.'+format,raw)
    task=running(owner,user)
    result=invoke(task,'lumen_files_read',{'id':str(row['id'])})
    assert result['text'] and result['evidence']['sha256']==row['sha256']
    assert result['evidence']['format']==('text' if format=='txt' else format)
    assert result['open_url']=='/?app=reader&file='+str(row['id'])
    assert result['revision']==1


def test_real_document_tool_continuation_and_unattached_versions(isolated_database):
    owner,user=account()
    raw='漢字 🙂\n'*15000
    row=immutable_file(uuid4(),user['data_owner'],user,'Long.txt',raw.encode())
    task=running(owner,user)
    first=invoke(task,'lumen_files_read',{'id':str(row['id'])})
    assert first['next_offset']==60000
    with pytest.raises(HTTPException) as missing:
        invoke(task,'lumen_files_read',{'id':str(row['id']),'offset':60000})
    assert missing.value.status_code==422
    second=invoke(task,'lumen_files_read',{'id':str(row['id']),'offset':60000,'revision':1})
    assert first['text']+second['text']==raw and second['next_offset'] is None
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id=%s',(row['id'],))
    with pytest.raises(HTTPException):
        invoke(task,'lumen_files_read',{'id':str(row['id'])})


def test_real_document_tool_copy_is_confirmed_and_independent(isolated_database):
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'Selected.txt',b'Actual source')
    task=running(owner,user)
    snapshot=dict(kind='file',id=str(row['id']),revision=1,mode='copy',title='Confirmed copy',text='漢字 🙂\n'*12000)
    with connection() as db:
        db.execute('UPDATE tasks SET attachments=%s WHERE id=%s',(Jsonb([snapshot]),task['id']))
        db.execute('UPDATE files SET trashed=true WHERE id=%s',(row['id'],))
    task['attachments']=[snapshot]
    result=invoke(task,'lumen_files_read',{'id':str(row['id'])})
    assert result==dict(title='Confirmed copy',text=snapshot['text'])
    assert invoke(task,'lumen_files_read',{'id':str(row['id']).upper()})==result
    # The run reads its attachments from the stored task; an engine cannot hand it another copy.


def test_real_document_tool_reference_keeps_selected_history(isolated_database):
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'Selected.txt',b'Actual historical source')
    task=running(owner,user)
    reference=dict(kind='file',id=str(row['id']),revision=1,mode='reference')
    with connection() as db:
        db.execute('UPDATE tasks SET attachments=%s WHERE id=%s',(Jsonb([reference]),task['id']))
        db.execute('UPDATE files SET current=false WHERE id=%s',(row['id'],))
    task['attachments']=[reference]
    assert invoke(task,'lumen_files_read',{'id':str(row['id'])})['text']=='Actual historical source'


def test_real_document_tool_preserves_decoder_errors(isolated_database):
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'Encrypted.pdf',pdf(password='only-test'))
    task=running(owner,user)
    with pytest.raises(HTTPException) as rejected:
        invoke(task,'lumen_files_read',{'id':str(row['id'])})
    assert rejected.value.status_code==422
    assert rejected.value.headers=={'X-Lumen-Document-Error':'password_required'}


def test_task_cancellation_is_not_blocked_by_document_io(isolated_database, document_barrier):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic,sleep
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'Cancelable.txt',b'Content must remain withheld')
    task=running(owner,user)
    started,release=document_barrier
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(invoke,task,'lumen_files_read',{'id':str(row['id'])})
        try:
            deadline=monotonic()+8
            while not started.exists():
                assert monotonic()<deadline and not future.done()
                sleep(.01)
            before=monotonic()
            with connection() as db:
                db.execute("SET LOCAL lock_timeout='900ms'")
                db.execute("UPDATE tasks SET state='cancelled',generation=generation+1 WHERE id=%s",(task['id'],))
            assert monotonic()-before<1
        finally:
            release.write_text('release')
        with pytest.raises(HTTPException) as cancelled:
            future.result(timeout=10)
        # The cancelled run's connection ends; nothing of the read is returned.
        assert cancelled.value.status_code in (409,503)


def test_real_describe_source_uses_its_own_receipt_and_page_default(isolated_database):
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'View.pdf',pdf())
    task=running(owner,user)
    args={'id':str(row['id']),'revision':1,'question':'Describe this page'}
    call=receipt(task,'lumen_files_describe',args)
    result=rust_tools.execute(task,'lumen_files_describe',{**args,'page':1},call)
    assert result['_image']['mime_type']=='image/jpeg' and result['evidence']['format']=='pdf'
    # Receipt and arguments come from the one dispatcher call that starts the mode; they cannot differ.


@pytest.mark.parametrize('question', ['🙂'*4000, '\x01'*4000])
def test_paired_visual_source_accepts_the_declared_question_budget(isolated_database, question):
    owner,user=account()
    row=immutable_file(uuid4(),user['data_owner'],user,'View.pdf',pdf())
    device=owner.post('/api/devices',json={'name':'Synthetic paired reader','capabilities':['tasks','artifacts','drive']}).json()
    task=dict(actor_id=user['id'],data_owner=user['data_owner'],attachments=[],tool_device_id=device['id'])
    value=rust_tools.execute(task,'lumen_files_describe',{'id':str(row['id']),'revision':1,'question':question},uuid4())
    assert value['_image']['mime_type']=='image/jpeg'




def test_real_document_tool_reports_only_metadata_for_unsupported_sources(isolated_database):
    import io
    import wave
    owner,user=account()
    task=running(owner,user)
    out=io.BytesIO()
    with wave.open(out,'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\0'*32000)
    for name,raw in [('Real.wav',out.getvalue()),('Real.bin',b'Actual binary bytes')]:
        row=immutable_file(uuid4(),user['data_owner'],user,name,raw)
        result=invoke(task,'lumen_files_read',{'id':str(row['id'])})
        assert result['content_status']=='metadata_only' and result['evidence']['metadata_only']
        assert 'not been read or transcribed' in result['text']
        if name.endswith('wav'):
            assert result['coverage']['audio']['sample_rate']==16000
            assert result['coverage']['audio']['duration_seconds']==1
