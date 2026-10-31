"""Document parsing is bounded, read-only and provides stable location labels."""
from io import BytesIO
import subprocess
import zipfile

import pytest
from fastapi import HTTPException

from server import resource_text


def pdf(text='Invoice total CHF 123.45', password=None):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer=PdfWriter()
    page=writer.add_blank_page(width=612,height=792)
    font=writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')}))
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
    content=DecodedStreamObject()
    content.set_data(f'BT /F1 12 Tf 20 740 Td ({text}) Tj ET'.encode())
    page[NameObject('/Contents')]=writer._add_object(content)
    if password is not None:
        writer.encrypt(password)
    stream=BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_readable_pdf_with_recoverable_header_and_empty_open_password():
    for data in (b'\n'+pdf(),pdf(password='')):
        assert 'CHF 123.45' in resource_text.extract(data,'pdf')



def test_page_image_does_not_claim_a_missing_text_layer():
    original = pdf('Known text layer 482.70')
    image = resource_text.read_portion(BytesIO(original), 'pdf', page=1)
    assert image['coverage']['text_extraction_performed'] is False
    assert 'not inspected' in image['text']
    assert 'pages_without_text' not in image['coverage']
    text = resource_text.read_portion(BytesIO(original), 'pdf')
    assert text['coverage']['text_extraction_performed'] is True
    assert 'Known text layer 482.70' in text['text']


def test_password_and_invalid_documents_have_distinct_diagnostics():
    for data,code in ((pdf(password='not-in-logs'),'password_required'),(b'not a PDF','parse_failed')):
        with pytest.raises(HTTPException) as error:
            resource_text.extract(data,'pdf')
        assert error.value.headers['X-Lumen-Document-Error']==code
        assert 'not-in-logs' not in str(error.value.detail)


@pytest.mark.parametrize('format', ['PNG', 'JPEG', 'PDF'])
def test_scanned_invoice_and_image_are_read_with_local_ocr(format):
    from PIL import Image, ImageDraw, ImageFont
    image=Image.new('RGB',(1600,700),'white')
    draw=ImageDraw.Draw(image)
    font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',48)
    draw.text((80,100),'Invoice 2026-001',fill='black',font=font)
    draw.text((80,220),'Total CHF 123.45',fill='black',font=font)
    buffer=BytesIO()
    image.save(buffer,format=format)
    result=resource_text.read_portion(BytesIO(buffer.getvalue()),'pdf' if format=='PDF' else 'image')
    assert '123.45' in result['text']
    assert result['blocks'][0]['method']=='ocr'
    assert result['blocks'][0]['location']==({'page':1} if format=='PDF' else {'image':1})


def test_word_table_rows_headers_and_excel_formula_provenance():
    data=archive({'word/document.xml':'<document><p><t>Invoice</t></p><tbl><tr><tc><p><t>Amount</t></p></tc><tc><p><t>123.45</t></p></tc></tr></tbl></document>',
                  'word/header1.xml':'<header><p><t>Company header</t></p></header>'})
    text=resource_text.extract(data,'docx')
    assert 'Amount\t123.45' in text and 'Table row' in text
    assert text.count('123.45')==1 and 'Company header' in text


def test_opendocument_sheet_keeps_names_cells_and_formula_without_execution():
    xml='<document xmlns:t="urn:table"><t:table t:name="Budget"><t:table-row><t:table-cell><p>CHF</p></t:table-cell><t:table-cell t:formula="of:=1+1"><p>2</p></t:table-cell></t:table-row></t:table></document>'
    value=resource_text.extract(archive({'content.xml':xml}),'ods')
    assert 'Budget!R1C1: CHF' in value and 'Budget!R1C2: 2 [formula: of:=1+1]' in value


def test_cache_hit_is_detached_bounded_and_passes_pdf_resume_only_to_matching_version(monkeypatch):
    monkeypatch.setattr(resource_text,'_cache',resource_text.OrderedDict())
    monkeypatch.setattr(resource_text,'_cache_bytes',0)
    identity=('owner','file',1,'hash','pdf')
    calls=[]
    def first(resume):
        calls.append(resume)
        return dict(text='A'*60000,next_offset=60000,_resume=dict(page=19,base=59000))
    result=resource_text.cached(identity,0,None,first)
    result['text']='changed'
    assert resource_text.cached(identity,0,None,first)['text']=='A'*60000
    assert calls==[None]
    def second(resume):
        calls.append(resume)
        return dict(text='last',next_offset=None)
    resource_text.cached(identity,60000,None,second)
    assert calls[-1]==dict(page=19,base=59000)
    resource_text.cached(('owner','file',2,'new-hash','pdf'),60000,None,second)
    assert calls[-1] is None
    monkeypatch.setattr(resource_text,'MAX_CACHE_BYTES',100)
    resource_text.cached(('other',),0,None,lambda r:dict(text='X'*200))
    assert resource_text._cache_bytes<=100


def test_ocr_launcher_failure_is_not_interpreted_as_document_text(tmp_path):
    import os
    import sys
    from pathlib import Path
    worker=Path(resource_text.__file__).with_name('resource_portion_worker.py')
    result=subprocess.run([sys.executable,'-I',str(worker),'ocr',str(tmp_path),str(os.getpid())],capture_output=True)
    assert result.returncode != 0 and result.stdout == b''


def archive(parts):
    stream=BytesIO()
    with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for name,value in parts.items():z.writestr(name,value)
    return stream.getvalue()


def test_office_locations_order_and_cached_formula_only():
    ppt=archive({'ppt/presentation.xml':'<p xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sldIdLst><sldId r:id="b"/><sldId r:id="a"/></sldIdLst><sections><sldId id="123"/></sections></p>',
                 'ppt/_rels/presentation.xml.rels':'<rels><r Id="a" Target="slides/slide1.xml"/><r Id="b" Target="slides/slide2.xml"/></rels>',
                 'ppt/slides/slide1.xml':'<p><t>Second</t></p>','ppt/slides/slide2.xml':'<p><t>First</t></p>'})
    value=resource_text.extract(ppt,'pptx')
    assert value.index('Slide 1\nFirst')<value.index('Slide 2\nSecond')
    sheet=archive({'xl/workbook.xml':'<book xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheet name="Budget" r:id="s"/></book>',
                   'xl/_rels/workbook.xml.rels':'<rels><r Id="s" Target="worksheets/sheet1.xml"/></rels>',
                   'xl/worksheets/sheet1.xml':'<sheet><c r="A1"><f>1+1</f><v>2</v></c><c r="B1"><f>SUM(9,9)</f></c></sheet>',
                   'xl/vbaProject.bin':'DO NOT EXECUTE OR READ'})
    value=resource_text.extract(sheet,'xlsm')
    assert 'Budget!A1: 2' in value and 'Budget!B1: [formula; no saved value] SUM(9,9)' in value
    assert 'DO NOT EXECUTE' not in value


@pytest.mark.parametrize('xml',[
    b'<!DOCTYPE document [<!ENTITY attack "expanded">]><document><p><t>&attack;</t></p></document>',
    '<!DOCTYPE document [<!ENTITY attack "expanded">]><document/>'.encode('utf-16'),
    b'X'*(8*1024**2+1),
    b'<document><p><t>'+b'x'*60001+b'</t></p></document>',
])
def test_malformed_entity_archive_and_text_limits_fail_closed(xml):
    with pytest.raises(HTTPException) as error:resource_text.extract(archive({'word/document.xml':xml}),'docx')
    assert error.value.status_code==422


def test_many_zip_entries_empty_and_corrupt_documents_are_rejected():
    for data in (archive({f'part{i}':b'' for i in range(10001)}),archive({'word/document.xml':'<document/>'}),b'not ZIP'):
        with pytest.raises(HTTPException):resource_text.extract(data,'docx')


def test_parser_child_has_no_provider_environment_and_timeout_is_visible(monkeypatch):
    original=subprocess.Popen
    def inspect(*args,**kwargs):
        assert kwargs['env']=={'LANG':'C.UTF-8'}
        assert '-I' in args[0] and kwargs['start_new_session']
        return original(*args,**kwargs)
    monkeypatch.setattr(subprocess,'Popen',inspect)
    assert 'safe' in resource_text.extract(archive({'word/document.xml':'<document><p><t>safe</t></p></document>'}),'docx')
    def timeout(*args,**kwargs):raise subprocess.TimeoutExpired(args[0],8)
    monkeypatch.setattr(subprocess,'Popen',timeout)
    with pytest.raises(HTTPException) as error:resource_text.extract(b'zip','docx')
    assert error.value.status_code==422


def test_capability_is_metadata_only_and_keeps_plain_text_compatibility(monkeypatch):
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:pytest.fail('Capability ran a parser'))
    assert resource_text.capability(dict(name='slides.pptx',mime='application/octet-stream',size=40))['supported']
    assert not resource_text.capability(dict(name='model.iso',mime='application/octet-stream',size=40))['supported']
    assert resource_text.capability(dict(name='slides.pptx',mime='application/octet-stream',size=64*1024**2+1))['supported']
    assert resource_text.extract(b'','text')==''


def test_audio_and_unknown_files_can_be_inspected_without_claiming_text_support():
    for name, mime in [('clip.wav', 'audio/wav'), ('disk.iso', 'application/octet-stream')]:
        value = resource_text.capability(dict(name=name, mime=mime, size=100))
        assert value['inspectable'] is True
        assert value['supported'] is False


def test_wav_header_facts_are_not_a_transcript():
    import wave
    stream = BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(b'\0\0' * 50240)
    value = resource_text.read_portion(BytesIO(stream.getvalue()), 'wav')
    assert value['coverage']['content_read'] is False
    assert value['coverage']['audio'] == dict(channels=1, sample_rate=16000, bits_per_sample=16,
                                            frames=50240, duration_seconds=3.14, compression='NONE')
    assert value['blocks'][0]['method'] == 'metadata'
    assert 'not transcribed' in value['text']
    assert value['next_offset'] is None


def test_location_labels_do_not_turn_empty_slides_paragraphs_or_pdf_pages_into_sources():
    from pypdf import PdfWriter
    writer=PdfWriter();writer.add_blank_page(width=72,height=72);stream=BytesIO();writer.write(stream)
    for data,format in ((stream.getvalue(),'pdf'),(archive({'ppt/slides/slide1.xml':'<slide><p/></slide>'}),'pptx'),(archive({'word/document.xml':'<document><p/></document>'}),'docx')):
        with pytest.raises(HTTPException):resource_text.extract(data,format)


def test_multisource_batch_does_not_start_more_parsers_after_its_budget(monkeypatch):
    from server import context
    from uuid import uuid4
    calls=[];clock=iter([0,1,15])
    monkeypatch.setattr(context,'monotonic',lambda:next(clock))
    monkeypatch.setattr(context,'read',lambda *a,**kw:(calls.append(True) or dict(title='Source',text='A')))
    ref=context.ContextRef(id=uuid4(),kind='file',revision=1)
    with pytest.raises(HTTPException) as error:context.prepare(None,[ref,ref])
    assert error.value.status_code==504 and len(calls)==1
