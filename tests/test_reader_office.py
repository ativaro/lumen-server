"""Actual shared parser/API, not mocked Office previews."""
from uuid import uuid4
from server.files import immutable_file
from server.db import connection
from test_auth import account
from test_project_sync import paired
from test_resource_text import archive


def documents():
    word = archive({'word/document.xml':'<document><p><t>Alpine Reader äö 漢字</t></p></document>'})
    excel = archive({'xl/workbook.xml':'<book xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheet name="Budget" r:id="s"/></book>',
                     'xl/_rels/workbook.xml.rels':'<rels><r Id="s" Target="worksheets/sheet1.xml"/></rels>',
                     'xl/worksheets/sheet1.xml':'<sheet><c r="A1" t="inlineStr"><is><t>Alpine Reader</t></is></c><c r="B1"><f>1+1</f><v>2</v></c></sheet>'})
    ppt = archive({'ppt/slides/slide1.xml':'<p><p><t>Alpine Reader</t></p></p>'})
    odt = archive({'content.xml':'<document><p>Alpine Reader</p></document>'})
    ods = archive({'content.xml':'<document><table name="Budget"><table-row><table-cell><p>Alpine Reader</p></table-cell></table-row></table></document>'})
    odp = archive({'content.xml':'<document><page><p>Alpine Reader</p></page><page><p>Second slide</p></page></document>'})
    return dict(docx=word,docm=word,xlsx=excel,xlsm=excel,pptx=ppt,pptm=ppt,odt=odt,ods=ods,odp=odp)


def test_nine_office_formats_read_in_server_mobile_endpoint_with_version_and_rights(isolated_database):
    client,user=account(); stranger,_=account()
    for extension,raw in documents().items():
        file=immutable_file(uuid4(),user['data_owner'],user,'Reading.'+extension,raw,mime='text/plain')
        path=f"/api/drive/documents/{file['id']}/content"
        response=client.get(path,params={'revision':1})
        assert response.status_code==200,(extension,response.text)
        value=response.json()
        assert value['reading']['format']==extension and 'Alpine Reader' in value['text']
        assert value['blocks'] and value['next_offset'] is None
        if extension in ('pptx','pptm','odp'): assert value['blocks'][0]['location']['slide']==1
        assert stranger.get(path,params={'revision':1}).status_code==404
        assert client.get(path,params={'revision':2}).status_code==409
        with connection() as db:
            assert db.execute('SELECT size FROM files WHERE id=%s',(file['id'],)).fetchone()['size']==len(raw)
    old=immutable_file(uuid4(),user['data_owner'],user,'Old.doc',b'not a modern Office ZIP')
    response=client.get(f"/api/drive/documents/{old['id']}/content",params={'revision':1})
    assert response.status_code==422 and 'binäre Officeformat' in response.json()['detail']


def test_local_desktop_read_keeps_no_drive_file_and_rechecks_device(isolated_database,monkeypatch):
    from server import resource_text
    owner,user=account(); desktop,device=paired(owner,['drive']); denied,_=paired(owner,[])
    path='/bridge/drive/documents/read?format=docx'
    raw=documents()['docx']
    assert denied.post(path,content=raw).status_code==403
    response=desktop.post(path,content=raw)
    assert response.status_code==200,response.text
    assert 'Alpine Reader' in response.json()['text']
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
    original=resource_text.read_portion
    def revoked(*args,**kwargs):
        value=original(*args,**kwargs)
        with connection() as db: db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
        return value
    monkeypatch.setattr(resource_text,'read_portion',revoked)
    assert desktop.post(path,content=raw).status_code in (401,403)


def test_office_portion_continues_without_losing_unicode():
    from io import BytesIO
    from server.resource_text import read_portion
    raw=archive({'word/document.xml':'<document>'+''.join('<p><t>Alpine ä 漢字 '+str(i)+'</t></p>' for i in range(1400))+'</document>'})
    first=read_portion(BytesIO(raw),'docx'); second=read_portion(BytesIO(raw),'docx',first['next_offset'])
    assert first['next_offset']==60000
    assert '1399' in second['text'] and second['next_offset'] is None


def test_pinning_an_in_memory_stream_does_not_take_a_second_parser_slot(monkeypatch):
    from io import BytesIO
    from threading import BoundedSemaphore
    from server import resource_text
    monkeypatch.setattr(resource_text,'_parser_slots',BoundedSemaphore(1))
    assert 'Alpine' in resource_text.read_portion(BytesIO(documents()['docx']),'docx')['text']
