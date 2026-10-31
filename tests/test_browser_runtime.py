import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from server import browser_runtime as browser


@pytest.fixture
def runtime(monkeypatch):
    owner,other,context,identity=map(str,[uuid4(),uuid4(),uuid4(),uuid4()])
    configurations={owner:{'builder':{'title':'Test browser','host':'test-host','config':'/private/test-config',
                                    'browser':{'title':'Playwright','command':['test-browser']}}},other:{}}
    calls=[];closed=[]
    monkeypatch.setattr(browser,'providers',lambda user:configurations.get(user,{}))
    monkeypatch.setattr(browser.code_ssh,'arguments',lambda target:['test-host'])
    monkeypatch.setattr(browser.code_stdio,'connect',lambda params:{'stack':SimpleNamespace(close=lambda:closed.append(True)),
                                                                  'lock':threading.Lock()})
    names=['browser_navigate','browser_snapshot','browser_take_screenshot','browser_tabs']
    def send(item,method,params):
        if method=='tools/list':return {'tools':[{'name':name,'inputSchema':{'type':'object'}} for name in names]}
        calls.append(params)
        return {'content':[{'type':'text','text':'changed once'}]}
    monkeypatch.setattr(browser.code_stdio,'send',send)
    manager=browser.Sessions();manager.watching=True
    yield manager,owner,other,context,identity,configurations,calls,closed
    manager.close_all()


def test_separate_owner_context_and_idempotent_start(runtime):
    manager,owner,other,context,identity,_,calls,closed=runtime
    first=manager.start(owner,identity,context,'builder')
    assert manager.start(owner,identity,context,'builder')==first
    assert len(manager.listing(owner,context)['items'])==1
    assert manager.listing(other,context)['items']==[]
    with pytest.raises(ValueError):manager.current(other,identity,context)
    with pytest.raises(ValueError):manager.current(owner,identity,str(uuid4()))
    with pytest.raises(ValueError):manager.start(other,str(uuid4()),context,'builder')
    assert not calls and not closed


def test_takeover_blocks_model_but_allows_human_then_releases(runtime):
    manager,owner,_,context,identity,_,calls,closed=runtime
    manager.start(owner,identity,context,'builder')
    command={'name':'browser_navigate','arguments':{'url':'https://example.invalid'}}
    with pytest.raises(ValueError,match='übernehmen'):manager.call(owner,identity,context,'tools/call',command,human=True)
    row=manager.change(owner,identity,context,1,True)
    with pytest.raises(ValueError,match='übernommen'):manager.call(owner,identity,context,'tools/call',command)
    manager.call(owner,identity,context,'tools/call',command,human=True,call_id=str(uuid4()))
    manager.change(owner,identity,context,row['revision'],False)
    manager.call(owner,identity,context,'tools/call',command,call_id=str(uuid4()))
    assert len(calls)==2
    manager.close(owner,identity);assert closed==[True]
    with pytest.raises(ValueError):manager.call(owner,identity,context,'tools/call',command)


def test_unknown_action_is_never_replayed(runtime,monkeypatch):
    manager,owner,_,context,identity,_,calls,_=runtime
    manager.start(owner,identity,context,'builder')
    def fail(*args):calls.append('sent');raise TimeoutError('response lost')
    monkeypatch.setattr(browser.code_stdio,'send',fail)
    command={'name':'browser_navigate','arguments':{'url':'https://example.invalid'}};call_id=str(uuid4())
    with pytest.raises(TimeoutError):manager.call(owner,identity,context,'tools/call',command,call_id=call_id)
    assert manager.call(owner,identity,context,'tools/call',command,call_id=call_id)['isError']
    assert calls==['sent']
    with pytest.raises(ValueError):manager.call(owner,identity,context,'tools/call',dict(command,arguments={}),call_id=call_id)


def test_changed_or_expired_target_stops_calls(runtime):
    manager,owner,_,context,identity,configs,calls,_=runtime
    manager.start(owner,identity,context,'builder')
    configs[owner]={}
    with pytest.raises(ValueError,match='freigegeben'):manager.current(owner,identity,context)
    assert not calls


def test_closing_during_action_does_not_return_obsolete_result(runtime,monkeypatch):
    manager,owner,_,context,identity,_,_,closed=runtime
    manager.start(owner,identity,context,'builder');entered=threading.Event();resume=threading.Event();errors=[]
    def blocked(*args):entered.set();assert resume.wait(3);return {'content':[]}
    monkeypatch.setattr(browser.code_stdio,'send',blocked)
    def invoke():
        try:manager.call(owner,identity,context,'tools/call',{'name':'browser_snapshot'},call_id=str(uuid4()))
        except ValueError as error:errors.append(error)
    thread=threading.Thread(target=invoke);thread.start();assert entered.wait(3)
    manager.close(owner,identity);resume.set();thread.join(3)
    assert errors and closed==[True] and not thread.is_alive()


def test_slow_start_does_not_block_another_owner_and_can_be_cancelled(runtime,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    manager,owner,other,context,identity,configs,_,closed=runtime
    configs[other]=configs[owner]
    original=browser.code_stdio.connect;entered=threading.Event();resume=threading.Event();count=0
    def connect(params):
        nonlocal count
        count+=1
        if count==1:entered.set();assert resume.wait(3)
        return original(params)
    monkeypatch.setattr(browser.code_stdio,'connect',connect)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(manager.start,owner,identity,context,'builder');assert entered.wait(3)
        try:
            second=pool.submit(manager.start,other,str(uuid4()),context,'builder').result(timeout=1)
            assert second['target']=='builder'
            manager.close(owner,identity)
        finally:resume.set()
        with pytest.raises(ValueError):first.result(timeout=2)
    assert closed==[True]


def test_viewing_does_not_keep_an_idle_browser_alive(runtime,monkeypatch):
    manager,owner,_,context,identity,_,_,_=runtime
    manager.start(owner,identity,context,'builder')
    item=manager.current(owner,identity,context);item['touched']=100
    monkeypatch.setattr(browser.time,'monotonic',lambda:200)
    manager.call(owner,identity,context,'tools/call',{'name':'browser_snapshot'},human=True)
    assert item['touched']==100
    monkeypatch.setattr(browser.time,'monotonic',lambda:1301)
    with pytest.raises(ValueError,match='abgelaufen'):manager.current(owner,identity,context)


def test_unpaused_tab_mutations_also_require_takeover(runtime):
    manager,owner,_,context,identity,_,calls,_=runtime
    manager.start(owner,identity,context,'builder')
    with pytest.raises(ValueError,match='übernehmen'):
        manager.call(owner,identity,context,'tools/call',{'name':'browser_tabs','arguments':{'action':'close'}},human=True)
    assert not calls


def test_takeover_marks_pause_while_remote_action_finishes(runtime,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    manager,owner,_,context,identity,_,_,_=runtime
    manager.start(owner,identity,context,'builder');entered=threading.Event();resume=threading.Event()
    def blocked(*args):entered.set();assert resume.wait(3);return {'content':[]}
    monkeypatch.setattr(browser.code_stdio,'send',blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        call=pool.submit(manager.call,owner,identity,context,'tools/call',{'name':'browser_snapshot'})
        assert entered.wait(3)
        try:
            result=pool.submit(manager.change,owner,identity,context,1,True).result(timeout=1)
            assert result['paused']
        finally:resume.set()
        call.result(timeout=2)
    with pytest.raises(ValueError,match='übernommen'):manager.call(owner,identity,context,'tools/call',{'name':'browser_snapshot'})
