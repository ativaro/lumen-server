"""Synthetic PDF workshop tests through `lumen-backend pdf-codec`. Run with unittest; no service, database or model."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, ByteStringObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from native_worker import binary
from test_rust_isolate import PYTHON


def pdf_object(value):
    """Plain values as PDF objects: str is a name, bytes a string; references pass unchanged."""
    if isinstance(value, dict):
        return DictionaryObject({NameObject('/' + key): pdf_object(item) for key, item in value.items()})
    if isinstance(value, list):
        return ArrayObject(pdf_object(item) for item in value)
    if isinstance(value, str):
        return NameObject('/' + value)
    if isinstance(value, bytes):
        return ByteStringObject(value)
    return NumberObject(value) if isinstance(value, int) else value


def document(path, *, text=b'Hello', pages=2, image_only=False, annotation='Link', catalog=None):
    writer = PdfWriter()

    def stream(data, **attrs):
        value = DecodedStreamObject()
        value.set_data(data)
        value.update(pdf_object(attrs))
        return writer._add_object(value.flate_encode())

    font = writer._add_object(pdf_object(dict(Type='Font', Subtype='Type1', BaseFont='Helvetica')))
    image = stream(b'\xff\x00\x00', Type='XObject', Subtype='Image', Width=1,
                   Height=1, ColorSpace='DeviceRGB', BitsPerComponent=8)
    for _ in range(pages):
        content = b'0 0 1 rg 30 20 40 40 re f q 40 0 0 40 100 20 cm /Image Do Q\n'
        if not image_only:
            content += b'BT /F1 20 Tf 30 150 Td (' + text + b') Tj ET'
        page = writer.add_blank_page(600, 200)
        page.update(pdf_object(dict(Resources=dict(Font=dict(F1=font), XObject=dict(Image=image)),
                                    Contents=stream(content))))
        if annotation:
            link = writer._add_object(pdf_object(dict(Type='Annot', Subtype=annotation, Rect=[30, 100, 80, 120],
                                                      A=dict(S='URI', URI=b'https://example.invalid/retained'))))
            page.update(pdf_object(dict(Annots=[link])))
    writer._root_object.update(pdf_object(catalog or {}))
    writer.write(path)


def folder(root, raw, name='source.pdf'):
    """What the native owner prepares in its private folder: a read-only source copy beside `work`."""
    (root / 'work').mkdir(mode=0o700, exist_ok=True)
    source = root / name
    source.write_bytes(raw)
    source.chmod(0o400)
    return source


def run(root, request, **overrides):
    """One `lumen-backend pdf-codec` call on the private folder `root`; the result stays in `work/result.pdf`."""
    result = subprocess.run([str(binary()), 'pdf-codec', str(root), str(os.getpid())],
                            input=json.dumps(request).encode(), capture_output=True,
                            env={**os.environ, **overrides}, timeout=30, check=True)
    return json.loads(result.stdout)


class PdfCore(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='lumen-pdf-test-', dir=os.environ.get('LUMEN_PDF_QA_ROOT'))
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / 'original.pdf'
        document(self.source)
        self.before = self.source.read_bytes()

    def tearDown(self):
        self.assertEqual(self.source.read_bytes(), self.before)
        self.temporary.cleanup()

    def run_pdf(self, action='inspect', raw=None, prepare=None, environment=None, **request):
        """One codec call in a fresh private folder: its reply and the `work` folder it left."""
        root = Path(tempfile.mkdtemp(dir=self.root))
        raw = self.before if raw is None else raw
        source = folder(root, raw)
        if prepare:
            prepare(root, source)
        reply = run(root, dict(request, action=action), **(environment or {}))
        if not prepare:
            self.assertEqual(source.read_bytes(), raw)
        return reply, root / 'work'

    def manifest(self, **kwargs):
        reply, work = self.run_pdf(**kwargs)
        self.assertEqual(list(work.iterdir()), [], reply)
        return reply['result']['report']

    def refused(self, reply, work):
        """The generic failure, without a result and without anything left behind."""
        self.assertEqual(reply.get('status'), 422, reply)
        self.assertEqual(list(work.iterdir()), [])

    def program(self, body):
        """A stand-in for the document core: `body` runs behind the real boundary, its order in `order`."""
        path = self.root / 'synthetic-document-core'
        path.write_text('#!' + PYTHON + ' -I\nimport json,os,sys\norder=json.load(sys.stdin)\n' + body)
        path.chmod(0o700)
        return dict(LUMEN_DOCUMENT_BIN=str(path))

    def test_real_isolated_inspect_write_preserves_pages_images_vectors_links_and_original(self):
        manifest = self.manifest()
        self.assertNotIn('path', manifest)
        self.assertEqual(manifest['fingerprint'], hashlib.sha256(self.before).hexdigest())
        self.assertEqual(manifest['pages'], 2)
        self.assertEqual([item['parts'] for item in manifest['segments']], [['Hello'], ['Hello']])
        translated = {item['id']: ['Hallo'] for item in manifest['segments']}
        reply, work = self.run_pdf('write', manifest=manifest, translations=translated)
        result = reply['result']
        self.assertEqual(result['profile'], 'compose-pdf-offline/1')
        self.assertNotIn('path', result['report'])
        self.assertEqual([item.name for item in work.iterdir()], ['result.pdf'])
        raw = (work / 'result.pdf').read_bytes()
        independent = subprocess.run(['/usr/bin/pdftotext', '-', '-'], input=raw,
                                     capture_output=True, timeout=5, check=True,
                                     env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
        self.assertEqual(independent.stdout.decode().count('Hallo'), 2)
        output, original = PdfReader(BytesIO(raw)), PdfReader(BytesIO(self.before))
        self.assertEqual(len(output.pages), 2)
        with pdfium.PdfDocument(raw) as shown, pdfium.PdfDocument(self.before) as expected:
            for index in range(2):
                page, source = output.pages[index], original.pages[index]
                self.assertEqual(page.extract_text(), 'Hallo')
                self.assertEqual(len(page.images), len(source.images))
                self.assertEqual(page.mediabox, source.mediabox)
                self.assertEqual(page['/Annots'][0].get_object()['/A']['/URI'], 'https://example.invalid/retained')
                after, before = (pdf[index].render(scale=1).to_pil() for pdf in (shown, expected))
                self.assertEqual(before.getpixel((40, 160)), (0, 0, 255))
                self.assertEqual(before.getpixel((110, 160)), (255, 0, 0))
                for point in ((40, 160), (110, 160)):
                    self.assertEqual(after.getpixel(point), before.getpixel(point))
        self.assertEqual(result['report']['reduced'], [])

    def test_layout_reduction_is_reported_and_overflow_never_returns_a_partial_file(self):
        manifest = self.manifest()
        parts = {item['id']: ['Hellooo'] for item in manifest['segments']}
        reduced = self.run_pdf('write', manifest=manifest, translations=parts)[0]['result']['report']['reduced']
        self.assertEqual(len(reduced), 2)
        self.assertTrue(all(.6 <= item['scale'] < .99 for item in reduced))
        self.refused(*self.run_pdf('write', manifest=manifest,
                                   translations={item['id']: ['a ' * 1000] for item in manifest['segments']}))

    def test_pdf_manifest_and_translation_shapes_are_revalidated(self):
        manifest = self.manifest()
        valid = {item['id']: ['Hallo'] for item in manifest['segments']}
        self.assertIn('result', self.run_pdf('write', manifest=manifest, translations=valid)[0])
        for damaged in ({}, {**valid, 'unexpected': ['x']}, {**valid, '0': []},
                        {**valid, '0': ['']}, {**valid, '0': [12]}, {**valid, '0': ['x' * 30001]}):
            with self.subTest(damaged=repr(damaged)[:70]):
                self.refused(*self.run_pdf('write', manifest=manifest, translations=damaged))
        changed = {**manifest, 'fingerprint': '0' * 64}
        self.refused(*self.run_pdf('write', manifest=changed, translations=valid))
        altered = json.loads(json.dumps(manifest))
        altered['segments'][0]['rect'][0] += 1
        self.refused(*self.run_pdf('write', manifest=altered, translations=valid))
        self.refused(*self.run_pdf('write', manifest={**manifest, 'path': '/not/allowed'}, translations=valid))

    def test_malformed_image_only_annotations_and_forms_fail_explicitly(self):
        for raw in (b'not a PDF', b'%PDF-1.7\ntruncated'):
            self.refused(*self.run_pdf(raw=raw))
        # The same pages without the link are accepted, so each case below fails for its own difference.
        cases = (dict(annotation=None), dict(image_only=True, annotation=None), dict(annotation='Text'),
                 # An explicit form dictionary is rejected.
                 dict(catalog={'AcroForm': {'Fields': []}}))
        for index, options in enumerate(cases):
            other = self.root / ('unsupported-' + str(index) + '.pdf')
            document(other, **options)
            with self.subTest(options=options):
                if index:
                    self.refused(*self.run_pdf(raw=other.read_bytes()))
                else:
                    self.assertEqual(self.manifest(raw=other.read_bytes())['pages'], 2)

    def test_source_and_resource_limits_and_symlinks_fail_closed(self):
        self.assertEqual(self.manifest()['pages'], 2)  # The untouched folder is accepted.
        self.refused(*self.run_pdf(prepare=lambda root, source: (source.unlink(), source.symlink_to(self.source))))

        def large(root, source):
            source.chmod(0o600)
            os.truncate(source, 50 * 1024**2 + 1)
            source.chmod(0o400)

        self.refused(*self.run_pdf(prepare=large))
        self.refused(*self.run_pdf(prepare=lambda root, source: root.chmod(0o755)))
        self.refused(*self.run_pdf('shell'))

    def test_real_child_denies_network_host_reads_and_input_writes_without_inheriting_credentials(self):
        canary = self.root / 'synthetic-private-secret'
        canary.write_text('Synthetic canary; never a real service credential.')
        probe = f'''import resource,socket
assert 'LUMEN_DATABASE_URL' not in os.environ
assert 'OPENCODE_CONFIG_CONTENT' not in os.environ
assert 'SYNTHETIC_SERVICE_TOKEN' not in os.environ
assert resource.getrlimit(resource.RLIMIT_AS)[0] <= 1536*1024**2
assert resource.getrlimit(resource.RLIMIT_CPU)[0] <= 90
assert resource.getrlimit(resource.RLIMIT_FSIZE)[0] <= 64*1024**2
for operation in (lambda: socket.socket(socket.AF_INET),lambda: socket.socket(socket.AF_UNIX),lambda: open({str(canary)!r},'rb'),lambda: open(order['path'],'wb')):
 try: value=operation()
 except OSError: pass
 else:
  value.close()
  raise AssertionError('Boundary did not deny a forbidden operation')
# OCR runs as a descendant: it stays behind the same boundary.
descendant=os.fork()
if descendant==0:
 try: open({str(canary)!r},'rb')
 except OSError: os._exit(0)
 os._exit(1)
assert os.waitpid(descendant,0)[1]==0
assert open(order['path'],'rb').read(5)==b'%PDF-'
print(json.dumps(dict(probe='inside',command=sys.argv[1:])))
'''
        secrets = dict(LUMEN_DATABASE_URL='synthetic', OPENCODE_CONFIG_CONTENT='synthetic', SYNTHETIC_SERVICE_TOKEN='synthetic')
        report = self.manifest(environment={**secrets, **self.program(probe)})
        self.assertEqual((report['probe'], report['command']), ('inside', ['pdf-translate']))
        self.assertEqual(canary.read_text(), 'Synthetic canary; never a real service credential.')

    def test_inherited_unsupported_rtl_is_explicit(self):
        manifest = self.manifest()
        for text, accepted in (('Hallo', True), ('مرحبا', False)):
            reply, work = self.run_pdf('write', manifest=manifest,
                                       translations={item['id']: [text] for item in manifest['segments']})
            if accepted:
                self.assertIn('result', reply)
            else:
                self.refused(reply, work)

    def test_page_limit_and_signed_catalog_are_not_silently_reduced(self):
        for pages in (100, 101):
            sized = self.root / (str(pages) + '-pages.pdf')
            document(sized, pages=pages, annotation=None)
            if pages == 100:
                self.assertEqual(self.manifest(raw=sized.read_bytes())['pages'], 100)
            else:
                self.refused(*self.run_pdf(raw=sized.read_bytes()))
        signed = self.root / 'signed.pdf'
        document(signed, catalog={'Perms': {'DocMDP': 'synthetic-signature'}})
        self.refused(*self.run_pdf(raw=signed.read_bytes()))

    def test_child_output_symlink_cannot_make_parent_read_private_host_pdf(self):
        canary = self.root / 'synthetic-private.pdf'
        private = b'%PDF-1.7\nSynthetic private canary; never a real credential.\n'
        canary.write_bytes(private)
        manifest = self.manifest()
        forged = self.program(f'''os.symlink({str(canary)!r},order['output'])
print(json.dumps(dict(pages=1,reduced=[])))
''')
        reply, work = self.run_pdf('write', environment=forged, manifest=manifest,
                                   translations={item['id']: ['Hallo'] for item in manifest['segments']})
        self.assertEqual(reply.get('status'), 422, reply)
        self.assertTrue((work / 'result.pdf').is_symlink())
        self.assertEqual(canary.read_bytes(), private)

    def test_nonregular_or_empty_child_output_is_not_read_by_parent(self):
        manifest = self.manifest()
        # The last statement leaves a regular PDF: the stand-in itself is accepted, the others fail for their output.
        for statement in ("os.mkfifo(order['output'])", "os.mkdir(order['output'])", "open(order['output'],'wb').close()",
                          "open(order['output'],'wb').write(b'%PDF-1.7 synthetic')"):
            with self.subTest(statement=statement):
                forged = self.program(statement + '\nprint(json.dumps(dict(pages=1,reduced=[])))\n')
                reply, work = self.run_pdf('write', environment=forged, manifest=manifest,
                                           translations={item['id']: ['Hallo'] for item in manifest['segments']})
                self.assertTrue(os.path.lexists(work / 'result.pdf'))
                if 'synthetic' in statement:
                    self.assertEqual(reply['result']['report']['pages'], 1)
                else:
                    self.assertEqual(reply.get('status'), 422, reply)

    def test_exited_leader_does_not_leave_its_process_group_alive(self):
        leader = self.program('''import time
descendant=os.fork()
if descendant==0:
 while True: time.sleep(30)
open('synthetic-descendant.pid','w').write(str(descendant))
print(json.dumps(dict(pages=2)))
''')
        record = None
        try:
            reply, work = self.run_pdf(environment=leader)
            record = work / 'synthetic-descendant.pid'
            self.assertEqual(reply['result']['report']['pages'], 2)
            identity = int(record.read_text())
            for _ in range(30):
                try:
                    if Path('/proc/' + str(identity) + '/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                        break
                except (FileNotFoundError, ProcessLookupError):  # gone, also between open and read
                    break
                time.sleep(.01)
            else:
                self.fail('The PDF leader exited but its owned descendant remained alive')
        finally:
            if record and record.exists():
                try:
                    os.kill(int(record.read_text()), 9)
                except ProcessLookupError:
                    pass


# The batching, prompt, schema and answer checks of the PDF protocol are Rust unit tests in taskexec_pdf.rs.


if __name__ == '__main__':
    unittest.main()
