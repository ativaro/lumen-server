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


def test_password_and_invalid_documents_have_distinct_diagnostics():
    for data,code in ((pdf(password='not-in-logs'),'password_required'),(b'not a PDF','parse_failed')):
        with pytest.raises(HTTPException) as error:
            resource_text.extract(data,'pdf')
        assert error.value.headers['X-Lumen-Document-Error']==code
        assert 'not-in-logs' not in str(error.value.detail)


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
    original=subprocess.run
    def inspect(*args,**kwargs):
        assert kwargs['env']=={'LANG':'C.UTF-8'}
        assert '-I' in args[0] and kwargs['timeout']==8
        return original(*args,**kwargs)
    monkeypatch.setattr(subprocess,'run',inspect)
    assert 'safe' in resource_text.extract(archive({'word/document.xml':'<document><p><t>safe</t></p></document>'}),'docx')
    def timeout(*args,**kwargs):raise subprocess.TimeoutExpired(args[0],8)
    monkeypatch.setattr(subprocess,'run',timeout)
    with pytest.raises(HTTPException) as error:resource_text.extract(b'zip','docx')
    assert error.value.status_code==422


def test_capability_is_metadata_only_and_keeps_plain_text_compatibility(monkeypatch):
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:pytest.fail('Capability ran a parser'))
    assert resource_text.capability(dict(name='slides.pptx',mime='application/octet-stream',size=40))['supported']
    assert not resource_text.capability(dict(name='model.iso',mime='application/octet-stream',size=40))['supported']
    assert resource_text.capability(dict(name='slides.pptx',mime='application/octet-stream',size=64*1024**2+1))['supported']
    assert resource_text.extract(b'','text')==''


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
