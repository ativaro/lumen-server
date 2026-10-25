"""Large sources stay eligible while readers return bounded, resumable portions."""
import io
import zipfile

import pytest
from fastapi import HTTPException

from server import resource_text


@pytest.mark.parametrize(('name', 'mime'), [
    ('report.pdf', 'application/pdf'),
    ('notes.txt', 'text/plain'),
    ('data.csv', 'text/csv'),
    ('data.json', 'application/json'),
    ('report.docx', 'application/octet-stream'),
    ('slides.pptx', 'application/octet-stream'),
    ('budget.xlsx', 'application/octet-stream'),
])
def test_supported_type_remains_eligible_independent_of_original_size(name, mime):
    result = resource_text.capability(dict(name=name, mime=mime, size=1024**4))
    assert result['supported'], result['reason']
    assert not result['reason']


def test_large_video_keeps_the_unsupported_type_explanation():
    def reason(size):
        result = resource_text.capability(dict(name='IMG_1046.MOV', mime='video/quicktime', size=size))
        assert not result['supported']
        return result['reason']

    assert reason(5 * 1024**3) == reason(1)
    assert 'Dateityp' in reason(5 * 1024**3)
    assert 'Lesegrenze' not in reason(5 * 1024**3)


def portions(stream, format, maximum=8):
    """Follow opaque cursors and guard both output size and forward progress."""
    offset = 0
    resume = None
    values = []
    for _ in range(maximum):
        result = resource_text.read_portion(stream, format, offset=offset, **({'resume':resume} if resume else {}))
        resume = result.get('_resume')
        assert isinstance(result['text'], str)
        assert len(result['text']) <= 60000
        cursor = result['next_offset']
        assert result['truncated'] is (cursor is not None)
        values.append(result['text'])
        if cursor is None:
            return values
        assert isinstance(cursor, int) and cursor > offset
        offset = cursor
    pytest.fail('Source pagination did not finish within the fixture size')


def test_text_portions_preserve_multibyte_characters_and_content_after_first_limit(tmp_path):
    content = 'a' * 59999 + '🦊é漢字\n' * 16000 + '\nTHE_LAST_SOURCE_LINE'
    path = tmp_path / 'large-utf8.txt'
    path.write_text(content, encoding='utf-8')
    with path.open('rb') as stream:
        values = portions(stream, 'text')
    assert len(values) >= 3
    assert ''.join(values) == content
    assert 'THE_LAST_SOURCE_LINE' in values[-1]


def test_text_reader_uses_bounded_reads_from_a_real_file(tmp_path):
    class BoundedFile(io.BufferedReader):
        def read(self, size=-1):
            assert 0 <= size <= 1024**2, 'Reader tried to load an entire original file'
            return super().read(size)

    path = tmp_path / 'large.txt'
    with path.open('wb') as output:
        for _ in range(20):
            output.write(b'x' * 60000)
    with BoundedFile(io.FileIO(path, 'r')) as stream:
        first = resource_text.read_portion(stream, 'text')
    assert len(first['text']) <= 60000
    assert first['next_offset'] is not None and first['truncated']


@pytest.mark.parametrize('data', [b'invalid UTF-8 \xff', b'embedded\x00control'])
def test_text_validation_is_retained_for_portions(tmp_path, data):
    path = tmp_path / 'invalid.txt'
    path.write_bytes(data)
    with path.open('rb') as stream, pytest.raises(HTTPException) as error:
        resource_text.read_portion(stream, 'text')
    assert error.value.status_code == 422


def test_pdf_over_100_pages_is_resumable_and_reaches_the_last_page(tmp_path):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'),
        NameObject('/BaseFont'): NameObject('/Helvetica'),
    }))
    for index in range(121):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
        })
        text = f'PDF_PAGE_{index:03d} ' + 'visible text ' * 90
        content = DecodedStreamObject()
        content.set_data(f'BT /F1 10 Tf 20 740 Td ({text}) Tj ET'.encode('ascii'))
        page[NameObject('/Contents')] = writer._add_object(content)
    path = tmp_path / '121-pages.pdf'
    with path.open('wb') as output:
        writer.write(output)
    with path.open('rb') as stream:
        values = portions(stream, 'pdf')
    text = '\n'.join(values)
    assert len(values) >= 3
    assert 'PDF_PAGE_000' in text and 'PDF_PAGE_120' in text
    assert text.index('PDF_PAGE_000') < text.index('PDF_PAGE_120')


def test_docx_xml_over_8_mib_is_resumable_without_copying_the_original(tmp_path):
    path = tmp_path / 'large-document.docx'
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        with archive.open('word/document.xml', 'w') as xml:
            xml.write(b'<document><p><t>FIRST_PARAGRAPH ' + b'a' * 60000 + b'</t></p>')
            for _ in range(129):
                xml.write(b' ' * 65536)
            xml.write(b'<p><t>SECOND_PARAGRAPH ' + b'b' * 60000 + b' LAST_PARAGRAPH</t></p></document>')
    with zipfile.ZipFile(path) as archive:
        assert archive.getinfo('word/document.xml').file_size > 8 * 1024**2
    with path.open('rb') as stream:
        values = portions(stream, 'docx')
    text = '\n'.join(values)
    assert len(values) >= 3
    assert 'FIRST_PARAGRAPH' in text and 'SECOND_PARAGRAPH' in text and 'LAST_PARAGRAPH' in text
    assert text.index('FIRST_PARAGRAPH') < text.index('LAST_PARAGRAPH')
