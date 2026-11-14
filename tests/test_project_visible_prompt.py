"""Public user text stays separate from the private, persisted project horizon."""
import json
from uuid import uuid4
import httpx
import pytest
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




def test_new_project_question_does_not_rewrite_historical_user_prompts(isolated_database):
    client,user,project,note=setup()
    historical='Original question\n\nProject conversation: this existing text must remain unchanged.'
    existing=client.post('/api/tasks',json=dict(prompt=historical,idempotency_key=str(uuid4()))).json()
    response=start(client,project,'Eine neue Projektfrage')
    assert response.status_code==200,response.text
    assert client.get('/api/tasks/'+existing['id']).json()['prompt']==historical
