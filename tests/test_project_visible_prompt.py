"""Public user text stays separate from the private, persisted project horizon."""
import json
from uuid import uuid4
import httpx
import pytest
from server import engine
import native_worker as task_execution
from test_project_chat import setup,start


@pytest.mark.parametrize('question',[
    '  Welche Quellen kann ich in diesem Projekt verwenden?\n',
    '\nWhat is the next step for this project?  ',
    'Erkläre das Zitat: Project conversation: ... Use lumen_project_read.\n',
])
def test_project_question_public_prompt_and_title_are_only_user_text(isolated_database,question):
    client,user,project,note=setup()
    task=start(client,project,question).json()['task'];expected=question.strip()
    assert task['prompt']==expected
    assert task['title']==expected[:100]
    assert task['project_context']['id']==project['id']
    saved=client.get('/api/tasks/'+task['id']).json()
    assert saved['prompt']==expected
    assert client.get('/api/conversations/'+task['conversation_id']).json()['prompt']==expected


def test_running_prompt_is_clean_but_engine_followup_and_rerun_keep_private_horizon(isolated_database,monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    client,user,project,note=setup();question='Welche Quellen gehören zu diesem Projekt?'
    task=start(client,project,question).json()['task'];requests=[];current={}
    monkeypatch.setattr(engine,'engine',lambda *args,**kwargs:('http://synthetic-engine','synthetic-engine-password'))
    monkeypatch.setattr(engine,'load_config',lambda *args:{'model':'synthetic/model'})
    client_type=httpx.Client;async_client_type=httpx.AsyncClient
    def handle(request):
        if request.url.path=='/session':return httpx.Response(200,json={'id':'synthetic-session'})
        if request.url.path.endswith('/abort'):return httpx.Response(200,json=True)
        assert request.method=='POST' and request.url.path=='/session/synthetic-session/message'
        payload=json.loads(request.content);requests.append(payload)
        running=client.get('/api/tasks/'+current['id']).json()
        assert running['state']=='running'
        assert running['prompt']==current['prompt']
        assert running['project_context']['id']==project['id']
        # This is the real engine HTTP payload, not a manually assembled prompt.
        text=payload['parts'][0]['text']
        assert 'User request:\n'+current['prompt']+'\n\nContext and actual execution history:' in text
        assert 'Only this project, its permitted source snapshots and actual results from explicitly delegated remote MCP tools establish project facts.' in text
        assert project['id'] in text and project['title'] in text
        assert 'Use lumen_project_read to discover available sources' in text
        assert 'lumen_project_source_read for a relevant source/version' in text
        assert 'Never infer missing project facts from general knowledge or memory.' in text
        catalogue=json.JSONDecoder().raw_decode(payload['system'].split('Available application tools: ',1)[1])[0]
        assert {item['name'] for item in catalogue}=={'lumen_project_read','lumen_project_source_read',
            'lumen_project_source_describe','lumen_project_tasks','lumen_project_task_read','lumen_wait'}
        return httpx.Response(200,json={'info':{'role':'assistant','time':{'completed':1},'structured':dict(action='answer',text='Synthetic project answer')},'parts':[]})
    monkeypatch.setattr(engine.httpx,'Client',lambda **kwargs:client_type(transport=httpx.MockTransport(handle),**kwargs))
    monkeypatch.setattr(engine.httpx,'AsyncClient',lambda **kwargs:async_client_type(transport=httpx.MockTransport(handle),**kwargs))
    def run(value,prompt):
        current.update(id=value['id'],prompt=prompt);task_execution.execute(value['id'])
        saved=client.get('/api/tasks/'+value['id']).json()
        assert saved['state']=='completed',(saved.get('error'),requests)
        assert saved['prompt']==prompt and saved['project_context']['id']==project['id']
        return saved
    first=run(task,question)
    followup='Please explain the project sources.'
    response=client.post('/api/tasks',json=dict(prompt=followup,parent_id=first['id'],idempotency_key=str(uuid4())))
    assert response.status_code==200,response.text
    second=run(response.json(),followup)
    response=client.post('/api/tasks/'+second['id']+'/rerun',json=dict(revision=second['revision'],request_id=str(uuid4())))
    assert response.status_code==200,response.text
    run(response.json(),followup)
    assert len(requests)==3
    assert client.get('/api/tasks/'+first['id']).json()['prompt']==question


def test_new_project_question_does_not_rewrite_historical_user_prompts(isolated_database):
    client,user,project,note=setup()
    historical='Original question\n\nProject conversation: this existing text must remain unchanged.'
    existing=client.post('/api/tasks',json=dict(prompt=historical,idempotency_key=str(uuid4()))).json()
    response=start(client,project,'Eine neue Projektfrage')
    assert response.status_code==200,response.text
    assert client.get('/api/tasks/'+existing['id']).json()['prompt']==historical
