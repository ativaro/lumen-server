import pytest
from rust_tool_fixture import drive_tools as drive_tools

pytestmark = pytest.mark.usefixtures('drive_tools')

def item(): return dict(title='回答',text='短い答え',evidence='短い答え',kind='preference',scope='global',path='',source_answer='',confirmed=False,correction=False)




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
