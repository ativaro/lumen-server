import io
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.request
import pytest
from server.code_events import stream, visible


def test_only_selected_session_data_is_relayed():
    assert visible({'type':'message.part.delta','properties':{'sessionID':'ses_1'}}, 'ses_1')
    assert not visible({'type':'message.part.delta','properties':{'sessionID':'ses_other'}}, 'ses_1')
    assert not visible({'type':'mcp.status.changed','properties':{'sessionID':'ses_1'}}, 'ses_1')
    assert not visible({'type':'message.updated','properties':None}, 'ses_1')


def test_stream_drops_foreign_profile_events_and_bounds_frames():
    class Handler:
        wfile=io.BytesIO()
        def send_response(self,code):assert code==200
        def send_header(self,*args):pass
        def end_headers(self):pass
    class Projects:
        def engine_request(self,*args):
            return io.BytesIO(b'data: {"type":"message.updated","properties":{"sessionID":"other","secret":"hidden"}}\n\ndata: {"type":"message.updated","properties":{"sessionID":"selected","info":{"id":"msg_1"}}}\n\n')
    handler=Handler();stream(handler,Projects(),{},'selected')
    assert b'hidden' not in handler.wfile.getvalue()
    assert b'msg_1' in handler.wfile.getvalue()
    assert b'heartbeat' in handler.wfile.getvalue()


def test_pinned_engine_emits_real_session_events(tmp_path):
    binary=Path(__file__).parents[2]/'release/engine-permissions/engine-output/opencode'
    if not binary.exists():pytest.skip('Pinned acceptance binary not present')
    from server.code_runner import free_port
    port=free_port()
    env={'PATH':os.defpath,'HOME':str(tmp_path),'XDG_DATA_HOME':str(tmp_path/'data'),
         'XDG_CONFIG_HOME':str(tmp_path/'config'),'XDG_CACHE_HOME':str(tmp_path/'cache'),
         'OPENCODE_DISABLE_AUTOUPDATE':'true','OPENCODE_DISABLE_PROJECT_CONFIG':'true'}
    child=subprocess.Popen([str(binary),'serve','--hostname','127.0.0.1','--port',str(port),'--pure'],env=env,cwd=tmp_path,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    def request(path,body=None):
        return urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:'+str(port)+path,
            data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'}),timeout=5)
    try:
        for _ in range(100):
            try:
                with request('/global/health') as r:assert json.load(r)['version']=='1.18.34'
                break
            except OSError:time.sleep(.05)
        else:raise AssertionError('Pinned engine did not start')
        with request('/session',{}) as r:session=json.load(r)['id']
        with request('/event') as events:
            with request('/session/'+session+'/message',{'noReply':True,'parts':[{'type':'text','text':'Synthetic streamed message'}]}) as r:json.load(r)
            found=False
            for _ in range(50):
                line=events.readline()
                if not line.startswith(b'data:'):continue
                value=json.loads(line[5:])
                if visible(value,session) and value['type']=='message.part.updated':
                    assert value['properties']['part']['text']=='Synthetic streamed message';found=True;break
            assert found
    finally:
        child.terminate();child.wait(timeout=5)
