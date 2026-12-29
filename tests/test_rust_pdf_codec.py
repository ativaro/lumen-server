"""Native supervision of the offline document core (`lumen-document`) behind `isolate`."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import sys

import pytest
from native_worker import binary
from test_compose_pdf_jobs import ready as ready, environment as environment
from test_pdf_workshop import folder, run


def directory(ready, root, name='source.pdf'):
    return folder(root,ready['raw'],name)


def test_native_pdf_inspection_uses_the_existing_real_layout_reader(ready):
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root)
        reply=run(root,{'action':'inspect'})
        assert reply['result']['profile']=='compose-pdf-offline/1',reply
        report=reply['result']['report']
        # What the fixture is known to contain: two pages, each with the one line "Hello".
        assert 'path' not in report and report['fingerprint']==hashlib.sha256(ready['raw']).hexdigest()
        assert report['pages']==2 and report['characters']==10
        assert [(row['id'],row['page'],row['parts']) for row in report['segments']]==[('0',0,['Hello']),('1',1,['Hello'])]
        assert source.read_bytes()==ready['raw']


@pytest.mark.parametrize('forged_path', [False, True])
def test_native_pdf_layout_write_remains_bound_to_its_source_manifest(ready, forged_path):
    from pypdf import PdfReader
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root)
        manifest=run(root,{'action':'inspect'})['result']['report']
        translations={row['id']:['Hallo'] for row in manifest['segments']}
        if forged_path:
            manifest={**manifest,'path':'/not/allowed'}
        reply=run(root,{'action':'write','manifest':manifest,'translations':translations})
        if forged_path:
            assert reply['status']==422,reply
        else:
            assert 'result' in reply,reply
            assert 'Hallo' in PdfReader(root/'work/result.pdf').pages[0].extract_text()
        assert source.read_bytes()==ready['raw']


@pytest.mark.parametrize('redacted', [False, True])
def test_native_pdf_exports_real_pages_and_preserves_pinned_sources(ready, redacted):
    page={'source':0,'page':1,'rotation':90,'boxes':[[.1,.1,.3,.3]] if redacted else []}
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root,'source00.pdf')
        reply=run(root,{'action':'export','pages':[page],'ocr':False,'dpi':200,'languages':'deu+eng'})
        assert reply['result']['report']=={'pages':1,'ocr':False,'originals_unchanged':True,'redacted':redacted},reply
        assert (root/'work/result.pdf').read_bytes().startswith(b'%PDF-')
        assert source.read_bytes()==ready['raw']


def test_native_pdf_local_ocr_exports_an_actual_searchable_layer(ready):
    from pypdf import PdfReader
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        directory(ready,root,'source00.pdf')
        page={'source':0,'page':1,'rotation':0,'boxes':[[0,.9,.05,.95]]}
        reply=run(root,{'action':'export','pages':[page],'ocr':True,'dpi':200,'languages':'deu+eng'})
        assert reply['result']['report']['ocr'] is True,reply
        assert PdfReader(root/'work/result.pdf').pages[0].extract_text().strip()


def test_native_pdf_recognition_reads_in_the_named_languages(ready):
    # No image carries data of this name: recognition can only fail if the name reaches it.
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        directory(ready,root,'source00.pdf')
        page={'source':0,'page':1,'rotation':0,'boxes':[[0,.9,.05,.95]]}
        reply=run(root,{'action':'export','pages':[page],'ocr':True,'dpi':200,'languages':'nothing'})
        assert 'result' not in reply,reply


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
        except (FileNotFoundError,ProcessLookupError):  # gone between open and read
            return False
    with tempfile.TemporaryDirectory(dir=ready['scratch']) as name:
        root=Path(name)
        source=directory(ready,root,'source00.pdf')
        request={'action':'export','pages':[{'source':0,'page':1,'rotation':0,'boxes':[[0,.9,.05,.95]]}]*2000,'ocr':True,'dpi':150,'languages':'deu+eng'}
        wrapper=tmp_path/'owned-pdf-parent.py'
        marker=tmp_path/'codec-pid'
        outcome=tmp_path/'codec-outcome.json'
        wrapper.write_text('import subprocess,os,json\nfrom pathlib import Path\n'
            'p=subprocess.Popen('+repr([str(binary()),'pdf-codec',str(root)])+'+[str(os.getpid())],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)\n'
            'Path('+repr(str(marker))+').write_text(str(p.pid))\n'
            'out,_=p.communicate('+repr(json.dumps(request).encode())+')\n'
            'Path('+repr(str(outcome))+').write_bytes(out)\n')
        parent=subprocess.Popen([str(Path(sys.prefix)/'bin/python'),'-I',str(wrapper)])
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
                    except (FileNotFoundError,ProcessLookupError):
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


@pytest.mark.parametrize('invalid', ['permissions','symlink','empty','program','shape'])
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
        elif invalid=='program':
            overrides['LUMEN_DOCUMENT_BIN']='/bin/false'
        else:
            request['command']='forbidden'
        reply=run(root,request,**overrides)
        assert reply['status']==422,reply
        assert not (root/'work/result.pdf').exists()
