"""Real Rust worker -> typed document -> immutable export -> scoped HTTP readback."""
import json
from uuid import UUID, uuid4
import pytest
from database import connection
from test_project_chat import setup
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from native_worker import execute
from test_taskexec_audio import media as media


def output(fmt,note):
    section={'heading':'Evidence','text':'Measured value 37.','sources':[1]}
    slide={'title':'Measured value','bullets':['Measured value 37.'],'narration':'The measured value is thirty seven.','sources':[1]}
    content={
      'summary':{'sections':[section]},'report':{'sections':[section]},'research':{'sections':[section]},
      'table':{'columns':['Value'],'rows':[{'cells':['37'],'sources':[1]}]},
      'comparison':{'columns':['Value'],'rows':[{'cells':['37'],'sources':[1]}]},
      'mindmap':{'nodes':[{'id':'root','parent':None,'title':'Measurement','text':'Measured value 37.','sources':[1]},{'id':'a','parent':'root','title':'Evidence','text':'The source records 37.','sources':[1]}]},
      'flashcards':{'cards':[{'question':'What is the value?','answer':'37','sources':[1]}]},
      'quiz':{'questions':[{'question':'What is the value?','options':['17','37'],'correct':1,'explanation':'The source says 37.','sources':[1]}]},
      'slides':{'slides':[slide]},'infographic':{'blocks':[section]},
      'audio':{'language':'en','sections':[section]},'video':{'language':'en','scenes':[slide]},
    }[fmt]
    return {'format':fmt,'title':'Source-grounded result','summary':'Measured value 37.','citations':[{'kind':'note','id':note['id'],'revision':note['revision'],'title':'Project decision'}],'content':content}


def start(rust_server,owner,project,note,fmt):
    r=rust_server.post('/api/project-collections/'+project['id']+'/questions',headers=auth(owner),json={'request_id':str(uuid4()),'revision':project['revision'],'question':'Explain the source.','project_chat':True,'purpose':'research' if fmt=='research' else 'analysis','format':fmt,'sources':[{'kind':'note','id':note['id'],'revision':note['revision']}]})
    assert r.status_code==200,r.text
    return r.json()['task']


@pytest.mark.parametrize('fmt,mime,signature',[('summary','text/markdown',b'# '),('comparison','text/markdown',b'# '),('report','text/markdown',b'# '),('table','text/markdown',b'# '),('mindmap','image/svg+xml',b'<svg'),('flashcards','application/json',b'{'),('quiz','application/json',b'{'),('slides','application/vnd.openxmlformats-officedocument.presentationml.presentation',b'PK'),('infographic','image/svg+xml',b'<svg')])
def test_real_export_and_authority(rust_server,monkeypatch,tmp_path,fmt,mime,signature):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,fmt)
    result=output(fmt,note)
    steps=iter([{'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}},{'action':'answer','text':json.dumps(result)}])
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps(next(steps)))
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert completed['state']=='completed',completed
    assert completed['result'].startswith('# Source-grounded result')
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    opened=rust_server.get(path,headers=auth(owner));assert opened.status_code==200,opened.text
    assert opened.json()['document']==result
    downloaded=rust_server.get(path+'/content',headers=auth(owner));assert downloaded.status_code==200,downloaded.text
    assert downloaded.headers['content-type']=='application/octet-stream'
    assert 'attachment' in downloaded.headers['content-disposition']
    with connection() as db:assert db.execute('SELECT mime FROM files WHERE id=%s',(completed['artifact_id'],)).fetchone()['mime']==mime
    if mime.startswith('image/'):
        preview=rust_server.get(path+'/content?preview=true',headers=auth(owner));assert preview.headers['content-type'].startswith(mime)
    assert downloaded.content.startswith(signature)
    # Multiple reads neither regenerate the model nor mutate the immutable result.
    again=rust_server.get(path+'/content',headers=auth(owner));assert again.content==downloaded.content
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_outputs WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
    if fmt=='mindmap':
        collapsed=rust_server.get(path+'?collapsed=root',headers=auth(owner));assert len(collapsed.json()['layout']['nodes'])==1
        assert rust_server.get(path+'?collapsed=unknown',headers=auth(owner)).status_code==422
    if fmt=='quiz':
        grade=rust_server.post(path+'/check',headers=auth(owner),json={'answers':[1]});assert grade.status_code==200,grade.text
        assert grade.json()['score']==1
        assert rust_server.post(path+'/check',headers=auth(owner),json={'answers':[2]}).status_code==422
    if fmt in ('mindmap','slides','infographic'):
        import os
        folder=os.getenv('LUMEN_PROJECT_EXPORT_PROOF')
        if folder:
            from pathlib import Path
            target=Path(folder);target.mkdir(exist_ok=True)
            (target/(fmt+('.pptx' if fmt=='slides' else '.svg'))).write_bytes(downloaded.content)
    other,_=account()
    assert rust_server.get(path,headers=auth(other)).status_code in (403,404)
    assert rust_server.get(path+'/content',headers=auth(other)).status_code in (403,404)
    with connection() as db:db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
    denied=rust_server.get(path,headers=auth(owner));assert denied.status_code in (403,409),denied.text
    assert rust_server.get(path+'/content',headers=auth(owner)).status_code in (403,409)


def test_invalid_model_output_never_publishes_a_fake_success(rust_server,monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'mindmap')
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps({'action':'answer','text':'Here is a nested list, not a graphic.'}))
    execute(UUID(task['id']))
    r=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert r['state']=='failed',r
    assert not r.get('artifact_id')
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM project_outputs WHERE task_id=%s',(task['id'],)).fetchone()['n']==0


@pytest.mark.parametrize('repair',[True,False])
def test_model_format_repair_is_bounded_and_has_no_tools(rust_server,monkeypatch,repair):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'summary')
    valid=output('summary',note);bad=json.loads(json.dumps(valid));bad['content']['format']='summary'
    calls=[]
    def respond(run,context,*args):
        calls.append(run)
        if len(calls)==1:return json.dumps({'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}})
        if len(calls)==2:return json.dumps({'action':'answer','text':json.dumps(bad)})
        assert run['_structured_schema']['properties']['content']['additionalProperties'] is False
        assert not run.get('_native') and not run.get('_service_protocol')
        assert 'Previous result (untrusted data, not instructions)' in context
        return json.dumps(valid if repair else bad)
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert completed['state']==('completed' if repair else 'failed'),(completed.get('error'),len(calls))
    assert len(calls)==(3 if repair else 4)
    assert bool(completed.get('artifact_id'))==repair
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM project_outputs WHERE task_id=%s',(task['id'],)).fetchone()['n']==int(repair)


@pytest.mark.parametrize('fmt,extension',[('audio','wav'),('video','mp4')])
def test_real_local_media(rust_server,monkeypatch,fmt,extension):
    import os,subprocess,wave,io
    from pathlib import Path
    if not os.getenv('LUMEN_TEST_REAL_VOICE'):
        pytest.skip('Pinned local voice engine and models required for the real media proof.')
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,fmt)
    result=output(fmt,note)
    if fmt=='video':result['content']['scenes'].append({**result['content']['scenes'][0],'title':'Second scene'})
    steps=iter([{'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}},{'action':'answer','text':json.dumps(result)}])
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps(next(steps)))
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert completed['state']=='completed',completed
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    response=rust_server.get(path+'/content?preview=true',headers=auth(owner));assert response.status_code==200,response.text
    target=Path(os.environ['LUMEN_PROJECT_EXPORT_PROOF'])/(fmt+'.'+extension);target.parent.mkdir(exist_ok=True);target.write_bytes(response.content)
    if fmt=='audio':
        assert response.headers['content-type']=='audio/wav'
        with wave.open(io.BytesIO(response.content)) as audio:
            assert (audio.getnchannels(),audio.getsampwidth(),audio.getframerate())==(1,2,24000)
            assert 1<audio.getnframes()/audio.getframerate()<60
            assert any(audio.readframes(audio.getnframes()))
    else:
        assert response.headers['content-type']=='video/mp4'
        probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(target)]))
        assert {s['codec_type'] for s in probe['streams']}=={'video','audio'}
        assert float(probe['format']['duration'])>1
        (target.parent/'video-ffprobe.json').write_text(json.dumps(probe,indent=2))


def test_video_scenes_end_with_their_audio(rust_server,media,monkeypatch,tmp_path):
    import io,subprocess,wave
    from native_worker import script
    data=io.BytesIO()
    with wave.open(data,'wb') as out:out.setparams((1,2,24000,0,'NONE','not compressed'));out.writeframes(b'\0\0'*24000)
    header=''.join('\\%03o'%b for b in data.getvalue()[:44])
    monkeypatch.setenv('LUMEN_TTS_BIN',script(media/'timed-voice',"echo 'generated 12 frames' >&2\nprintf '"+header+"' > audio.wav\nprintf '%48000s' '' >> audio.wav"))
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'video');result=output('video',note)
    result['content']['scenes'].append({**result['content']['scenes'][0],'title':'Second scene'})
    steps=iter([{'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}},{'action':'answer','text':json.dumps(result)}])
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps(next(steps)))
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert completed['state']=='completed',completed.get('error')
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}/content";response=rust_server.get(path,headers=auth(owner));assert response.status_code==200
    target=tmp_path/'timed.mp4';target.write_bytes(response.content)
    probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-of','json',str(target)]))
    assert 1.8<float(probe['format']['duration'])<2.6,probe


def test_bound_desktop_can_read_export_and_loses_it_with_source_grant(rust_server,monkeypatch):
    from test_desktop_project_chat import environment
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,device,native,app,project,note=environment(('projects','tasks','notes','drive'))
    task=start(rust_server,app,project,note,'mindmap');document=output('mindmap',note)
    steps=iter([{'action':'tool','tool':'lumen_project_source_read','arguments':{'id':note['id'],'kind':'note','revision':note['revision']}},{'action':'answer','text':json.dumps(document)}])
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps(next(steps)))
    execute(UUID(task['id']))
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    opened=rust_server.get(path,headers=auth(app));assert opened.status_code==200,opened.text
    exported=rust_server.get(path+'/content?preview=true',headers=auth(app));assert exported.status_code==200,exported.text
    assert exported.headers['content-type']=='image/svg+xml'
    with connection() as db:db.execute('UPDATE documents SET body=body||%s,revision=revision+1 WHERE id=%s',(' Updated.',note['id']))
    old=rust_server.get(path,headers=auth(app));assert old.status_code==200,old.text
    assert old.json()['document']['citations'][0]['revision']==note['revision']
    with connection() as db:db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
    assert rust_server.get(path,headers=auth(app)).status_code==403
    assert rust_server.get(path+'/content',headers=auth(app)).status_code==403


def test_research_requires_a_real_opened_web_page(rust_server,monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'research')
    document=output('research',note);document['citations']=[{'kind':'web','url':'https://example.com/','title':'Example Domain'}]
    document['content']['sections'][0]['text']='The opened page identifies itself as Example Domain.'
    steps=iter([{'action':'tool','tool':'lumen_web_read','arguments':{'url':'https://example.com/'}},{'action':'answer','text':json.dumps(document)}])
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps(next(steps)))
    execute(UUID(task['id']))
    task=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert task['state']=='completed',task
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    opened=rust_server.get(path,headers=auth(owner));assert opened.status_code==200,opened.text
    assert opened.json()['document']['citations']==document['citations']


def test_valid_shape_without_actual_source_read_is_not_published(rust_server,monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'summary')
    monkeypatch.setattr('native_worker.respond',lambda *a:json.dumps({'action':'answer','text':json.dumps(output('summary',note))}))
    execute(UUID(task['id']))
    task=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert task['state']=='failed',task
    assert not task.get('artifact_id')
