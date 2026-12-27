"""Real Rust worker -> typed document -> immutable export -> scoped HTTP readback."""
import json
from uuid import UUID, uuid4
import pytest
from database import connection
from test_project_chat import setup
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_native_tools import web as web
from native_worker import execute
from test_taskexec_audio import media as media
from test_taskexec_tools import call,value


def read_source(run,note,n=2):
    """The scripted model reads the selected source with the tool of its run, as an engine would."""
    return value(call(run['_native'],'lumen_project_source_read',{'id':note['id'],'kind':'note','revision':note['revision']},n))


def hand_in(run, document, identity=7, accepted=True):
    response = call(run["_native"], "lumen_output_submit", {"document": document}, identity)
    assert bool(response.get("isError")) != accepted, response
    if accepted:
        assert value(response)["accepted"] is True
    return "Das Ergebnis wurde geprüft."


def reads_then(note,answer):
    """A scripted model that reads the selected source and then answers."""
    def respond(run,*a):
        read_source(run,note);return hand_in(run,json.loads(answer))
    return respond


def output(fmt,note):
    section={'heading':'Evidence','text':'Measured value 37.','sources':[1]}
    slide={'title':'Measured value','bullets':['Measured value 37.'],'narration':'The measured value is thirty seven.','sources':[1]}
    finding={'title':'Verify measurement','evidence':'The source reports 37.','next':'Check the measurement method.','sources':[1]}
    option={'title':'A','eligibility':'met','benefit':'Low cost','drawback':'Slower','scores':[8,2],'reasons':['Measured','Estimated'],'sources':[1]}
    nodes=[{'id':'root','parent':None,'title':'Measurement','text':'Measured value 37.','sources':[1]},{'id':'a','parent':'root','title':'Evidence','text':'The source records 37.','sources':[1]}]
    dialogue={'language':'en','sections':[section,{**section,'heading':'Reviewer','text':'The range is unclear.'}]}
    content={
      'living':{'findings':[{**finding,'kind':'finding'}]},
      'gaps':{'findings':[{**finding,'kind':'question'},{**finding,'kind':'research'}]},
      'action_plan':{'findings':[{**finding,'kind':kind} for kind in ('task','milestone','reminder')]},
      'decision':{'criteria':[{'title':'Cost','weight':80},{'title':'Time','weight':20}],'options':[option,{**option,'title':'B','scores':[2,8]},{**option,'title':'C','scores':[None,10]}]},
      'scenario':{'parameters':[{'title':'Hours','unit':'h','base':37,'min':1,'max':100,'assumption':'Source estimate','sources':[1]}],'unit':'min','terms':[{'coefficient':60,'factors':[1]}],'explanation':'','basis':[{'source':1,'quote':'Measured value 37.'}]},
      'explainer':{'diagram':{'nodes':nodes},'details':[{'node':n['id'],'term':'Measured input','example':'Repeat the reading','source':1,'quote':'Measured value 37.'} for n in nodes]},'debate':dialogue,'debate_audio':dialogue,'podcast':{**dialogue,'sections':dialogue['sections']*2},
      'summary':{'sections':[section]},'report':{'sections':[section],'facts':[{'label':'Recorded measurement','source':1,'quote':'Measured value 37.'}]},'research':{'sections':[section]},
      'table':{'columns':['Value'],'rows':[{'cells':['37'],'sources':[1]}]},
      'comparison':{'columns':['Value'],'rows':[{'cells':['37'],'sources':[1]}]},
      'mindmap':{'nodes':nodes},
      'flashcards':{'cards':[{'question':'What is the value?','answer':'37','sources':[1]}]},
      'quiz':{'questions':[{'question':'What is the value?','options':['17','37'],'correct':1,'explanation':'The source says 37.','sources':[1]}]},
      'slides':{'slides':[slide]},'infographic':{'blocks':[section]},
      'audio':{'language':'en','sections':[section]},'video':{'language':'en','scenes':[slide]},
    }[fmt]
    return {'format':fmt,'title':'Source-grounded result','summary':'Measured value 37.','citations':[{'kind':'note','id':note['id'],'revision':note['revision'],'title':'Project decision'}],'content':content}


def start(rust_server,owner,project,note,fmt,*,length="standard",question="Explain the source.",sources=None):
    r=rust_server.post('/api/project-collections/'+project['id']+'/questions',headers=auth(owner),json={'request_id':str(uuid4()),'revision':project['revision'],'question':question,'length':length,'project_chat':True,'purpose':'research' if fmt=='research' else 'analysis','format':fmt,'sources':sources or [{'kind':'note','id':note['id'],'revision':note['revision']}]})
    assert r.status_code==200,r.text
    return r.json()['task']


@pytest.mark.parametrize('fmt,mime,signature',[*((fmt,'text/markdown',b'# ') for fmt in ('living','decision','scenario','gaps','explainer','debate','action_plan')),('summary','text/markdown',b'# '),('comparison','text/markdown',b'# '),('report','text/markdown',b'# '),('table','text/markdown',b'# '),('mindmap','image/svg+xml',b'<svg'),('flashcards','application/json',b'{'),('quiz','application/json',b'{'),('slides','application/vnd.openxmlformats-officedocument.presentationml.presentation',b'PK'),('infographic','image/svg+xml',b'<svg')])
def test_real_export_and_authority(rust_server,monkeypatch,tmp_path,fmt,mime,signature):
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,fmt)
    result=output(fmt,note)
    raw=json.loads(json.dumps(result))
    if fmt=='scenario':raw['content']['explanation']='An unsupported claim about the source.'
    monkeypatch.setattr('native_worker.respond',reads_then(note,json.dumps(raw)))
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert completed['state']=='completed',completed.get('error')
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
    if fmt=='decision':
        assert opened.json()['calculation']['scores']==[6.8,3.2,None]
        assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[20,80]}).json()['scores']==[3.2,6.8,None]
        assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[0,0]}).json()['scores']==[None]*3
    if fmt=='scenario':
        assert opened.json()['calculation']=={'value':2220}
        for _ in range(2): assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[42],'save':True}).status_code==200
        assert rust_server.get(path,headers=auth(owner)).json()['settings']==[[42]]
        assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[50]}).json()=={'value':3000}
        assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[999]}).status_code==422
    if fmt=='action_plan':
        from datetime import datetime, timedelta, timezone
        later=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        for index in range(3):
            body={'index':index,'reminder':later if index==2 else None}
            response=rust_server.post(path+'/adopt',headers=auth(owner),json=body)
            assert response.status_code==200,response.text
            item=response.json()['id']
            assert rust_server.post(path+'/adopt',headers=auth(owner),json=body).json()=={'id':item}
            row=rust_server.get(f"/api/project-collections/{project['id']}/tasks/{item}",headers=auth(owner)).json()
            assert row['origin']['id']==task['id'] and row['origin']['finding']==index+1
            assert result['content']['findings'][index]['evidence'] not in row['notes']
            assert bool(row['reminder'])==(index==2)
        # The run had read a source: taking its words over makes the project's texts nothing of hers (354).
        with connection() as db:assert db.execute('SELECT holds_foreign FROM project_collections WHERE id=%s',(project['id'],)).fetchone()['holds_foreign'] is True
    if fmt=='living':
        with connection() as db:
            db.execute("UPDATE documents SET body='Corrected measurement: 41.',revision=revision+1 WHERE id=%s",(note['id'],))
        revision=note['revision']+1
        updated=output('living',{**note,'revision':revision})
        updated['content']['findings'][0].update(kind='review',evidence='The source now reports 41.')
        value={'request_id':str(uuid4()),'revision':task['project_context']['revision'],'question':'Update the findings','project_chat':True,'purpose':'analysis','format':'living','previous_output':task['id'],'sources':[{'kind':'note','id':note['id'],'revision':revision}]}
        newer=rust_server.post(f"/api/project-collections/{project['id']}/questions",headers=auth(owner),json=value)
        assert newer.status_code==200,newer.text
        nxt=newer.json()['task']['id']
        with connection() as db:db.execute("UPDATE documents SET revision=revision+1 WHERE id=%s",(note['id'],))  # saved once more before it starts
        checks=[]
        def update(run,context,*args):
            checks.append(context)
            read_source(run,{'id':value['sources'][0]['id'],'revision':value['sources'][0]['revision']})
            return hand_in(run,updated)
        monkeypatch.setattr('native_worker.respond',update)
        execute(UUID(nxt))
        assert any('previous_findings' in context and 'Verify measurement' in context for context in checks)
        second=rust_server.get(path.replace(task['id'],nxt),headers=auth(owner)).json()
        assert second['previous_output']==task['id'] and second['document']==updated
        first=rust_server.get(path,headers=auth(owner)).json()
        assert first['document']==result and first['editions']==[task['id'],nxt]
        status=rust_server.get(path.replace('/outputs/','/conversations/')+'/source-status',headers=auth(owner)).json()
        assert status['changed']==1 and status['added']==0

    if fmt in ('mindmap','explainer'):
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
    if fmt=='action_plan':
        assert rust_server.post(path+'/adopt',headers=auth(owner),json={'index':0}).status_code in (403,409)
    if fmt in ('decision','scenario'):
        assert rust_server.post(path+'/check',headers=auth(owner),json={'values':[1]}).status_code in (403,409)
    denied=rust_server.get(path,headers=auth(owner));assert denied.status_code in (403,409),denied.text
    assert rust_server.get(path+'/content',headers=auth(owner)).status_code in (403,409)


@pytest.mark.parametrize('fmt',['summary','scenario'])
def test_a_note_that_changes_while_the_result_is_written_does_not_end_it(rust_server,monkeypatch,fmt):
    """The result quotes what was read, its citation names the version the question was asked with, and the status says the note changed since."""
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,fmt);result=output(fmt,note)
    def respond(run,*a):
        read_source(run,note)
        with connection() as db:db.execute("UPDATE documents SET body='Written anew.',revision=revision+1 WHERE id=%s",(note['id'],))
        return hand_in(run,result)
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert completed['state']=='completed',completed.get('error')
    path=f"/api/project-collections/{project['id']}"
    opened=rust_server.get(f"{path}/outputs/{task['id']}",headers=auth(owner));assert opened.status_code==200,opened.text
    assert opened.json()['document']==result
    status=rust_server.get(f"{path}/conversations/{task['id']}/source-status",headers=auth(owner)).json()
    assert status['changed']==1 and status['outdated']


def test_invalid_model_output_never_publishes_a_fake_success(rust_server,monkeypatch):
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'mindmap')
    monkeypatch.setattr('native_worker.respond',lambda *a:'Here is a nested list, not a graphic.')
    execute(UUID(task['id']))
    r=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert r['state']=='failed',r
    assert not r.get('artifact_id')
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM project_outputs WHERE task_id=%s',(task['id'],)).fetchone()['n']==0


@pytest.mark.parametrize('repair',[True,False])
def test_model_corrects_format_through_the_same_tool_in_one_run(rust_server,monkeypatch,repair):
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'summary')
    valid=output('summary',note);bad=json.loads(json.dumps(valid));bad['content']['format']='summary'
    calls=[]
    def respond(run,context,*args):
        calls.append(run)
        read_source(run,note)
        hand_in(run,bad,3,False)
        if repair:
            hand_in(run,valid,4)
            hand_in(run,{**valid, "title":"A second submission"},5,False)
        return "The model's final message must never replace the document."
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert completed['state']==('completed' if repair else 'failed'),(completed.get('error'),len(calls))
    assert len(calls)==1
    assert bool(completed.get('artifact_id'))==repair
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM project_outputs WHERE task_id=%s',(task['id'],)).fetchone()['n']==int(repair)


@pytest.mark.parametrize('review',['supported','insufficient','revoked'])
def test_empty_decision_rechecks_real_readings_once(rust_server,monkeypatch,review):
    owner,_,project,note=setup();task=start(rust_server,owner,project,note,'decision')
    good=output('decision',note);empty={**good,'content':{'criteria':[],'options':[]}}
    calls=[]
    def respond(run,context,*args):
        calls.append(run)
        read_source(run,note)
        if review=='revoked':
            hand_in(run,empty)
            with connection() as db:
                db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
            return "Finished."
        return hand_in(run,good if review=='supported' else empty)
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    row=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    if review=='revoked':
        assert len(calls)==1 and not row.get('artifact_id')
    else:
        assert len(calls)==1 and row['state']=='completed',row.get('error')
        doc=rust_server.get(f"/api/project-collections/{project['id']}/outputs/{task['id']}",headers=auth(owner)).json()['document']
        assert doc==(good if review=='supported' else empty)


@pytest.mark.parametrize('fmt,extension',[('audio','wav'),('video','mp4')])
def test_real_local_media(rust_server,monkeypatch,fmt,extension):
    import os,subprocess,wave,io
    from pathlib import Path
    if not os.getenv('LUMEN_TEST_REAL_VOICE'):
        pytest.skip('Pinned local voice engine and models required for the real media proof.')
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,fmt)
    result=output(fmt,note)
    if fmt=='video':result['content']['scenes'].append({**result['content']['scenes'][0],'title':'Second scene'})
    monkeypatch.setattr('native_worker.respond',reads_then(note,json.dumps(result)))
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


@pytest.mark.parametrize('fmt',['debate_audio','podcast'])
def test_spoken_dialogue_uses_verified_turns(rust_server,media,monkeypatch,fmt):
    import wave,io
    from native_worker import script, VOICE_WAV
    # Verify the actual native synthesizer arguments and the turn-to-voice mapping.
    engine = script(media/"two-voices", """
previous=''
voice=''
for argument do
    if [ "$previous" = '--tts-speaker-file' ]; then voice=$argument; fi
    previous=$argument
done
test -s "$voice" || exit 1
IFS= read -r spoken < text.txt || true
case "$spoken" in
    *Measured*) test "${voice##*/}" = 'host-a.wav' || exit 1 ;;
    *range*) test "${voice##*/}" = 'host-b.wav' || exit 1 ;;
    *) exit 1 ;;
esac
echo 'generated 12 frames' >&2
printf '""" + VOICE_WAV + """' > audio.wav""")
    monkeypatch.setenv("LUMEN_TTS_BIN",engine)
    owner,_,project,note=setup()
    task=start(rust_server,owner,project,note,fmt)
    document=output(fmt,note)
    monkeypatch.setattr('native_worker.respond',reads_then(note,json.dumps(document)))
    execute(UUID(task['id']))
    url=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    view=rust_server.get(url,headers=auth(owner))
    assert view.status_code==200,view.text
    assert view.json()['document']==document
    wav=rust_server.get(url+'/content?preview=true',headers=auth(owner))
    assert wav.headers['content-type']=='audio/wav'
    with wave.open(io.BytesIO(wav.content)) as stream: assert stream.getnframes()>0


@pytest.mark.parametrize('fmt,repair,error',[('explainer',True,'quote'),('explainer',False,'quote'),('scenario',True,'formula'),('scenario',True,'quote'),('scenario',False,'quote'),('report',True,'quote'),('report',False,'quote')])
def test_model_repairs_source_quotes_and_computation(rust_server,monkeypatch,fmt,repair,error):
    owner,_,project,note=setup();task=start(rust_server,owner,project,note,fmt)
    good=output(fmt,note);bad=json.loads(json.dumps(good))
    if fmt=='explainer':bad['content']['details'][0]['quote']='This sentence is absent.'
    elif fmt=='report':bad['content']['facts'][0]['quote']='An invented measurement.'
    elif error=='quote':bad['content']['basis'][0]['quote']='Unsupported extra claim: 37.'
    else:bad['content']['terms'][0]['factors']=[2]
    calls=[]
    def respond(run,context,*args):
        calls.append(run)
        read_source(run,note)
        result=call(run['_native'],'lumen_output_submit',{'document':bad},3)
        assert result['isError'],result
        if error=='quote':
            assert 'Belegstelle' in result['content'][0]['text']
        if repair:
            hand_in(run,good,4)
        return "Finished."
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    result=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    if repair:
        assert result['state']=='completed',result.get('error')
        opened=rust_server.get(f"/api/project-collections/{project['id']}/outputs/{task['id']}",headers=auth(owner)).json()
        assert opened['document']==good
    else:
        assert result['state']=='failed' and 'Belegstelle' in result['error']
        assert not result.get('artifact_id')
    assert len(calls)==1


def test_video_scenes_end_with_their_audio(rust_server,media,monkeypatch,tmp_path):
    import io,subprocess,wave
    from native_worker import script
    data=io.BytesIO()
    with wave.open(data,'wb') as out:out.setparams((1,2,24000,0,'NONE','not compressed'));out.writeframes(b'\0\0'*24000)
    header=''.join('\\%03o'%b for b in data.getvalue()[:44])
    monkeypatch.setenv('LUMEN_TTS_BIN',script(media/'timed-voice',"echo 'generated 12 frames' >&2\nprintf '"+header+"' > audio.wav\nprintf '%48000s' '' >> audio.wav"))
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'video');result=output('video',note)
    result['content']['scenes'].append({**result['content']['scenes'][0],'title':'Second scene'})
    monkeypatch.setattr('native_worker.respond',reads_then(note,json.dumps(result)))
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert completed['state']=='completed',completed.get('error')
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}/content";response=rust_server.get(path,headers=auth(owner));assert response.status_code==200
    target=tmp_path/'timed.mp4';target.write_bytes(response.content)
    probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-of','json',str(target)]))
    assert 1.8<float(probe['format']['duration'])<2.6,probe


def test_bound_desktop_can_read_export_and_loses_it_with_source_grant(rust_server,monkeypatch):
    from test_desktop_project_chat import environment
    owner,user,device,native,app,project,note=environment(('projects','tasks','notes','drive'))
    task=start(rust_server,app,project,note,'mindmap');document=output('mindmap',note)
    monkeypatch.setattr('native_worker.respond',reads_then(note,json.dumps(document)))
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


def test_research_requires_a_real_opened_web_page(web,rust_server,monkeypatch):
    # The request names the page: after the search answered, the reader takes only an address the conversation has seen.
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'research',question='What does https://example.com/ say about itself?')
    document=output('research',note);document['citations']=[{'kind':'web','url':'https://example.com/','title':'Example Domain'}]
    document['content']['sections'][0]['text']='The opened page identifies itself as Example Domain.'
    def respond(run,*a):
        found=value(call(run['_native'],'lumen_web_search',{'query':'IANA example domains public documentation'},2))
        read=value(call(run['_native'],'lumen_web_read',{'url':'https://example.com/'},3))
        # Both were answered by the stand-in: nothing left the machine.
        assert 'Ein Stand-in-Treffer' in str(found) and 'Stand-in für https://example.com/' in str(read)
        return hand_in(run,document)
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    task=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert task['state']=='completed',task
    path=f"/api/project-collections/{project['id']}/outputs/{task['id']}"
    opened=rust_server.get(path,headers=auth(owner));assert opened.status_code==200,opened.text
    assert opened.json()['document']['citations']==document['citations']


@pytest.mark.parametrize("search,reading,accepted", [(True,"A recorded finding.",True),(False,"A recorded finding.",False),(True," ",False)])
def test_research_checks_discovery_and_readable_page_receipts(rust_server,monkeypatch,search,reading,accepted):
    from psycopg.types.json import Jsonb
    owner,_,project,note=setup()
    task=start(rust_server,owner,project,note,'research')
    document=output('research',note)
    url="https://example.org/archive"
    document["citations"]=[{"kind":"web","url":url,"title":"Public archive"}]
    calls=[("lumen_web_read",{"url":url,"text":reading})]
    if search:
        calls.append(("lumen_web_search",{"query":"public archive","text":"Public archive catalogue"}))
    with connection() as db:
        for name,result in calls:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result)
                SELECT %s,id,data_owner,actor_id,%s,'{}','completed',%s FROM tasks WHERE id=%s""",
                (uuid4(),name,Jsonb(result),task["id"]))
    monkeypatch.setattr('native_worker.respond',lambda run,*a:hand_in(run,document,accepted=accepted))
    execute(UUID(task['id']))
    result=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json()
    assert result["state"]==("completed" if accepted else "failed"),result.get("error")
    assert bool(result.get("artifact_id"))==accepted


def test_valid_shape_without_actual_source_read_is_not_published(rust_server,monkeypatch):
    owner,user,project,note=setup();task=start(rust_server,owner,project,note,'summary')
    monkeypatch.setattr('native_worker.respond',lambda run,*a:hand_in(run,output('summary',note),accepted=False))
    execute(UUID(task['id']))
    task=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner)).json();assert task['state']=='failed',task
    assert not task.get('artifact_id')


@pytest.mark.parametrize("policy", ["read", "inbox_tasks"])
def test_saved_policy_can_submit_only_its_checked_document(rust_server, monkeypatch, policy):
    from code_plans import node, plan
    from test_code_runtime_v3 import advance, start as start_flow
    from test_native_tools import rpc

    owner, _, project, source = setup()
    task = start(rust_server, owner, project, source, "summary")
    flow = plan({"kind": "text", "text": "Quelle prüfen"}, node("agent", "Prüfe die Quelle."))
    saved = owner.post("/api/code-library", json={"kind": "automation", "title": "Probe",
                       "definition": {"assistant_policy": policy, "flow": json.dumps(flow)}})
    saved.raise_for_status()
    url, run, _ = start_flow(owner, saved.json(), False)
    run = advance(owner, url, run)
    run = advance(owner, url, run)
    # The saved step provides the policy, the project task its selected source and output contract.
    with connection() as db:
        db.execute("UPDATE code_block_runs SET value=jsonb_set(value,'{steps,1,task_id}',to_jsonb(%s::text)) WHERE id=%s",
                   (task["id"], run["id"]))
        db.execute("UPDATE tasks SET idempotency_key=%s WHERE id=%s", (f"block:{run['id']}:output", task["id"]))
    correct = output("summary", source)

    def respond(run, *args):
        native = run["_native"]
        tools = rpc(native, "tools/list").json()["result"]["tools"]
        assert any(row["name"] == "lumen_output_submit" for row in tools), [row["name"] for row in tools]
        schema = next(row["inputSchema"] for row in tools if row["name"] == "lumen_output_submit")
        assert "content" in schema["properties"]["document"]["properties"]
        read_source(run, source)
        foreign = json.loads(json.dumps(correct))
        foreign["citations"][0]["id"] = str(uuid4())
        hand_in(run, foreign, 3, accepted=False)
        reply = rpc(native, "tools/call", {"name": "lumen_output_submit", "arguments": {"document": {**correct, "summary": "x" * (512 * 1024)}}}, 4)
        assert reply.status_code == 200 and "result" in reply.json(), (reply.status_code, reply.text[:500])
        too_big = reply.json()["result"]
        assert too_big["isError"] and "512" in too_big["content"][0]["text"]
        hand_in(run, correct, 5)
        hand_in(run, {**correct, "title": "Spätere Abgabe"}, 6, accepted=False)
        return "Abweichender letzter Modelltext"

    monkeypatch.setattr("native_worker.respond", respond)
    execute(UUID(task["id"]))
    opened = rust_server.get(f"/api/project-collections/{project['id']}/outputs/{task['id']}", headers=auth(owner))
    assert opened.status_code == 200, rust_server.get("/api/tasks/"+task["id"], headers=auth(owner)).json().get("error")
    assert opened.json()["document"] == correct


def test_submission_can_finish_while_sources_are_revalidated(rust_server, monkeypatch):
    """A receipt reader can hold its SHARE lock while checking the source task."""
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    owner, _, project, source = setup()
    task = start(rust_server, owner, project, source, "summary")
    document = output("summary", source)

    def respond(run, *args):
        read_source(run, source)
        # Pause the actual finisher immediately before it takes the receipt lock.
        # Both source reads below use the locks held by the ordinary run guard.
        with connection() as db:
            db.execute("""CREATE FUNCTION pause_receipt_finish() RETURNS trigger LANGUAGE plpgsql
                AS $$ BEGIN PERFORM pg_advisory_xact_lock(801771); RETURN NULL; END $$""")
            db.execute("""CREATE TRIGGER pause_receipt_finish BEFORE UPDATE OF result
                ON assistant_tool_calls FOR EACH STATEMENT EXECUTE FUNCTION pause_receipt_finish()""")
        try:
            with ThreadPoolExecutor(max_workers=1) as pool, connection() as gate, connection() as reader:
                gate.execute("SELECT pg_advisory_xact_lock(801771)")
                pid = gate.info.backend_pid
                submitted = pool.submit(hand_in, run, document)
                deadline = monotonic() + 4
                while monotonic() < deadline:
                    reader.execute("SELECT pg_stat_clear_snapshot()")
                    if reader.execute("""SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
                            AND %s=ANY(pg_blocking_pids(pid)) AND query LIKE 'UPDATE assistant_tool_calls SET result=%%'""",
                                      (pid,)).fetchone():
                        break
                    sleep(0.01)
                else:
                    raise AssertionError("submission did not reach its receipt update")
                locked = reader.execute("""SELECT id FROM assistant_tool_calls
                    WHERE task_id=%s AND name='lumen_output_submit' AND state='started' FOR SHARE""",
                                        (task["id"],)).fetchone()
                assert locked
                gate.commit()
                reader.execute("SET LOCAL statement_timeout='4s'")
                reader.execute("SELECT id,to_jsonb(data_owner),context_sources FROM tasks WHERE id=%s FOR SHARE",
                               (task["id"],)).fetchone()
                reader.commit()
                submitted.result(timeout=5)
        finally:
            with connection() as db:
                db.execute("DROP TRIGGER pause_receipt_finish ON assistant_tool_calls")
                db.execute("DROP FUNCTION pause_receipt_finish()")
        return "The report is ready."

    monkeypatch.setattr("native_worker.respond", respond)
    execute(UUID(task["id"]))
    opened = rust_server.get(f"/api/project-collections/{project['id']}/outputs/{task['id']}", headers=auth(owner))
    assert opened.status_code == 200, opened.text
    assert opened.json()["document"] == document


def test_two_concurrent_submissions_publish_exactly_one_document(rust_server, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    owner, _, project, source = setup()
    task = start(rust_server, owner, project, source, "summary")
    accepted = []

    def respond(run, *args):
        read_source(run, source)
        start_both = Barrier(2)

        def submit(number):
            document = {**output("summary", source), "title": f"Submitted document {number}"}
            start_both.wait(timeout=5)
            reply = call(run["_native"], "lumen_output_submit", {"document": document}, number)
            if reply.get("isError"):
                assert "bereits angenommen" in reply["content"][0]["text"], reply
            else:
                assert value(reply)["accepted"] is True
                accepted.append(document)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(submit, (8, 9)))
        return "The report is ready."

    monkeypatch.setattr("native_worker.respond", respond)
    execute(UUID(task["id"]))
    opened = rust_server.get(f"/api/project-collections/{project['id']}/outputs/{task['id']}", headers=auth(owner))
    assert opened.status_code == 200, opened.text
    assert accepted == [opened.json()["document"]]
    with connection() as db:
        states = db.execute("""SELECT state FROM assistant_tool_calls WHERE task_id=%s
            AND name='lumen_output_submit' ORDER BY state""", (task["id"],)).fetchall()
    assert [row["state"] for row in states] == ["completed", "failed"]
