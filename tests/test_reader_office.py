"""Actual shared parser/API, not mocked Office previews."""
from uuid import uuid4
from file_fixtures import immutable_file
from database import connection
from test_auth import account
from document_fixtures import archive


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




