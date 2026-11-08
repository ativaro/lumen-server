import pytest
from server.native_learning import LearningSession
from rust_tool_fixture import drive_tools as drive_tools

pytestmark = pytest.mark.usefixtures('drive_tools')

def event(): return LearningSession('短い答えが好きです。',[],{})
def item(): return dict(title='回答',text='短い答え',evidence='短い答え',kind='preference',scope='global',path='',source_answer='',confirmed=False,correction=False)

def test_native_tools_require_context_evidence_and_single_submission():
    run=event()
    with pytest.raises(ValueError):run.call('lumen_memory_learn',dict(memories=[item()]))
    ctx=run.call('lumen_memory_learning_context',{});ctx['user_message']='modified copy'
    with pytest.raises(ValueError):run.call('lumen_memory_learn',dict(memories=[dict(item(),evidence='invented')]))
    assert run.items is None
    assert run.call('lumen_memory_learn',dict(memories=[item()]))['submitted']==1
    with pytest.raises(ValueError):run.call('lumen_memory_learn',dict(memories=[]))
    assert run.items==[item()]

def test_empty_is_valid_but_missing_tool_is_not_completion():
    run=event();assert run.items is None
    run.call('lumen_memory_learning_context',{})
    run.call('lumen_memory_learn',dict(memories=[]));assert run.items==[]

def test_unknown_and_manual_memory_cannot_be_corrected():
    for candidates in ([],[dict(path='one',memory=dict(automatic=False))]):
        run=LearningSession('短い答えが好きです。',candidates,{})
        run.call('lumen_memory_learning_context',{})
        with pytest.raises(ValueError):run.call('lumen_memory_learn',dict(memories=[dict(item(),path='one')]))

def test_shared_desktop_contract_matches():
    from pathlib import Path
    import os
    here=Path(__file__).resolve().parents[1]
    desktop=os.environ.get('LUMEN_DESKTOP_SOURCE')
    if not desktop:
        pytest.skip('Set LUMEN_DESKTOP_SOURCE to check the sibling Desktop contract')
    import ast
    def contract(path):
        source=path.read_text()
        return {node.targets[0].id: ast.get_source_segment(source,node.value)
                for node in ast.parse(source).body if isinstance(node,ast.Assign)
                and isinstance(node.targets[0],ast.Name)
                and node.targets[0].id in {'SKILL','ITEM','TOOLS','PROMPT'}}
    assert contract(here/'server/memory_agent.py') == contract(Path(desktop)/'memory_agent.py')
