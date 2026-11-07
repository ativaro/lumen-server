"""Native supervision of the actual unchanged offline Qt/PDF decoder."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys

import pytest
from test_compose_pdf_jobs import ready as ready, environment as environment


def run(root, request, **overrides):
    env={**os.environ,'LUMEN_READER_PYTHON':os.getenv('LUMEN_READER_PYTHON','/usr/bin/python3'),
        'LUMEN_READER_WORKER':str(Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'),**overrides}
    result=subprocess.run([env['LUMEN_RUST_TOOL_BINARY'],'pdf-codec',str(root),str(os.getpid())],
        input=json.dumps(request).encode(),capture_output=True,env=env,timeout=30,check=True)
    return json.loads(result.stdout)


def directory(ready, root, name='source.pdf'):
    (root/'work').mkdir(mode=0o700)
    source=root/name
    source.write_bytes(ready['raw'])
    source.chmod(0o400)
    return source


def test_native_pdf_inspection_uses_the_existing_real_layout_reader(ready):
    from server.compose_pdf_process import run as previous
    expected=previous('inspect',ready['original'],ready['scratch'],lambda:None)
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root)
        reply=run(root,{'action':'inspect'})
        assert reply['result']['profile']=='compose-pdf-offline/1',reply
        assert reply['result']['report']==expected
        assert source.read_bytes()==ready['raw']


@pytest.mark.parametrize('forged_path', [False, True])
def test_native_pdf_layout_write_remains_bound_to_its_source_manifest(ready, forged_path):
    from server.compose_pdf_process import run as previous
    from pypdf import PdfReader
    manifest=previous('inspect',ready['original'],ready['scratch'],lambda:None)
    translations={row['id']:['Hallo'] for row in manifest['segments']}
    if forged_path:
        manifest={**manifest,'path':'/not/allowed'}
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root)
        reply=run(root,{'action':'write','manifest':manifest,'translations':translations})
        if forged_path:
            assert reply['status']==422,reply
        else:
            assert 'result' in reply,reply
            assert 'Hallo' in PdfReader(root/'work/result.pdf').pages[0].extract_text()
        assert source.read_bytes()==ready['raw']


@pytest.mark.parametrize('redacted', [False, True])
def test_native_pdf_exports_real_pages_and_preserves_pinned_sources(ready, redacted):
    from server.compose_pdf_process import run as previous
    page={'source':0,'page':1,'rotation':90,'boxes':[[.1,.1,.3,.3]] if redacted else []}
    expected=previous('export',[ready['original']],ready['scratch'],lambda:None,pages=[page])
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root,'source00.pdf')
        reply=run(root,{'action':'export','pages':[page],'ocr':False,'dpi':200})
        assert reply['result']['report']==expected['report'],reply
        assert (root/'work/result.pdf').read_bytes().startswith(b'%PDF-')
        assert source.read_bytes()==ready['raw']


def test_native_pdf_local_ocr_exports_an_actual_searchable_layer(ready):
    from pypdf import PdfReader
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        directory(ready,root,'source00.pdf')
        page={'source':0,'page':1,'rotation':0,'boxes':[[0,.9,.05,.95]]}
        reply=run(root,{'action':'export','pages':[page],'ocr':True,'dpi':200})
        assert reply['result']['report']['ocr'] is True,reply
        assert PdfReader(root/'work/result.pdf').pages[0].extract_text().strip()


def test_native_pdf_parent_death_stops_the_actual_ocr_descendants(ready, tmp_path):
    from time import monotonic,sleep
    def children(pid):
        try:
            return [int(v) for v in Path(f'/proc/{pid}/task/{pid}/children').read_text().split()]
        except FileNotFoundError:
            return []
    def running(pid):
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[0]!='Z'
        except FileNotFoundError:
            return False
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root,'source00.pdf')
        request={'action':'export','pages':[{'source':0,'page':1,'rotation':0,'boxes':[[0,.9,.05,.95]]}]*2000,'ocr':True,'dpi':150}
        wrapper=tmp_path/'owned-pdf-parent.py'
        marker=tmp_path/'codec-pid'
        outcome=tmp_path/'codec-outcome.json'
        env={**os.environ,'LUMEN_READER_PYTHON':os.getenv('LUMEN_READER_PYTHON','/usr/bin/python3'),
            'LUMEN_READER_WORKER':str(Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py')}
        wrapper.write_text('import subprocess,os,json\nfrom pathlib import Path\n'
            'p=subprocess.Popen('+repr([env['LUMEN_RUST_TOOL_BINARY'],'pdf-codec',str(root)])+'+[str(os.getpid())],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)\n'
            'Path('+repr(str(marker))+').write_text(str(p.pid))\n'
            'out,_=p.communicate('+repr(json.dumps(request).encode())+')\n'
            'Path('+repr(str(outcome))+').write_bytes(out)\n')
        parent=subprocess.Popen([str(Path(sys.prefix)/'bin/python'),'-I',str(wrapper)],env=env)
        observed=[]
        try:
            deadline=monotonic()+10
            while not marker.exists():
                assert monotonic()<deadline and parent.poll() is None
                sleep(.01)
            codec=int(marker.read_text())
            while not observed:
                assert monotonic()<deadline and parent.poll() is None, outcome.read_text() if outcome.exists() else 'No result'
                leaders=children(codec)
                workers=[pid for leader in leaders for pid in children(leader)]
                ocr=[]
                for worker in workers:
                    try:
                        command=Path(f'/proc/{worker}/cmdline').read_bytes()
                        if Path(os.fsdecode(command.split(b'\0',1)[0])).name=='tesseract':
                            ocr.append(worker)
                    except FileNotFoundError:
                        pass
                if ocr:
                    observed=[codec,*leaders,*ocr,*(pid for worker in ocr for pid in children(worker))]
                    break
                sleep(.005)
            parent.kill()
            parent.wait(timeout=3)
            deadline=monotonic()+3
            while any(running(pid) for pid in observed):
                assert monotonic()<deadline,observed
                sleep(.02)
            assert source.read_bytes()==ready['raw']
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=3)


@pytest.mark.parametrize('invalid', ['permissions','symlink','empty','interpreter','shape'])
def test_native_pdf_fails_closed_before_returning_a_result(ready, invalid):
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root)
        overrides={}
        request={'action':'inspect'}
        if invalid=='permissions':
            root.chmod(0o755)
        elif invalid=='symlink':
            source.unlink()
            source.symlink_to(ready['original'])
        elif invalid=='empty':
            source.chmod(0o600)
            source.write_bytes(b'')
        elif invalid=='interpreter':
            overrides['LUMEN_READER_PYTHON']='/bin/false'
        else:
            request['command']='forbidden'
        reply=run(root,request,**overrides)
        assert reply['status']==422,reply
        assert not (root/'work/result.pdf').exists()
