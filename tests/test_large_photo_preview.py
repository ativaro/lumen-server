"""Large originals are immutable; bounded offline children build the previews."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import zlib

from native_worker import binary


SOURCE = Path(__file__).resolve().parents[1]
MEDIA = Path(os.environ.get('LUMEN_PHOTO_BIN', SOURCE / 'media-tools' / '.test-lumen-media'))
PYTHON = os.environ.get('LUMEN_PHOTO_AI_PYTHON', '/usr/bin/python')


def system_python(code, *arguments):
    return subprocess.run([PYTHON, '-c', code, *map(str, arguments)],
                          capture_output=True, text=True, timeout=90, check=True)


def dimensions(path):
    result = system_python('import json,sys;from PIL import Image;'
                           'image=Image.open(sys.argv[1]);print(json.dumps(image.size))', path)
    return json.loads(result.stdout)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def decode(directory):
    return subprocess.run([PYTHON, '-m', 'server.photo_decode', str(directory), str(os.getpid())],
                          cwd=SOURCE, env={'LANG': 'C.UTF-8'}, capture_output=True, text=True, timeout=90)


def test_48mp_original_over_64_mib_builds_bounded_previews_without_mutation(tmp_path):
    assert MEDIA.is_file(), 'Build media-tools/.test-lumen-media before running the worker acceptance test'
    directory = tmp_path / 'large-photo'
    directory.mkdir()
    original = directory / 'original'
    system_python('from PIL import Image;import sys;'
                  'Image.new("RGB",(8000,6000),(30,95,160)).save(sys.argv[1],format="JPEG");'
                  'stream=open(sys.argv[1],"r+b");stream.truncate(64*1024**2+1024);stream.close()', original)
    assert original.stat().st_size > 64 * 1024**2
    before = digest(original)

    prepared = decode(directory)
    assert prepared.returncode == 0, prepared.stderr
    metadata = json.loads((directory / 'preview-source.json').read_text())
    assert (metadata['width'], metadata['height'], metadata['format']) == (8000, 6000, 'jpeg')
    width, height = dimensions(directory / 'preview-source.png')
    assert width > 0 and height > 0 and width * height <= 8000000

    # The worker's own renderer start (photo_codec.rs): the fixed binary behind `lumen-backend isolate`.
    spec = dict(root=str(directory), binary=str(MEDIA), argv=[str(MEDIA), str(original), str(directory)],
                env={'HOME': str(directory), 'LANG': 'C.UTF-8', 'GOMAXPROCS': '2', 'GOMEMLIMIT': '512MiB'},
                parent=os.getpid(), chdir=True, limits=dict(memory=2 << 30, file=8 << 20, cpu=60))
    result = subprocess.run([str(binary()), 'isolate', json.dumps(spec)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    metadata = json.loads(result.stdout)
    assert (metadata['width'], metadata['height'], metadata['format']) == (8000, 6000, 'jpeg')
    for name, maximum in [('thumbnail.jpg', 320), ('preview.jpg', 2048)]:
        width, height = dimensions(directory / name)
        assert 0 < width <= maximum and 0 < height <= maximum
        assert abs(width / height - 8000 / 6000) < 0.01
    assert digest(original) == before
    assert not (directory / 'variant.png').exists()


def test_detailed_23mp_jxl_can_decode_intermediate_over_64_mib(tmp_path):
    system_python('from PIL import Image;import os,sys;'
                  'Image.frombytes("RGB",(4800,4800),os.urandom(4800*4800*3)).save(sys.argv[1])',tmp_path/'input.png')
    subprocess.run(['cjxl',str(tmp_path/'input.png'),str(tmp_path/'original'),
                    '--effort=1','--distance=1','--num_threads=2'],check=True,capture_output=True,timeout=60)
    before = digest(tmp_path/'original')
    python = os.environ.get('LUMEN_PHOTO_AI_PYTHON','/usr/bin/python')
    result = subprocess.run([python,'-m','server.photo_decode',str(tmp_path),str(os.getpid()),'image/jxl'],
                            cwd=SOURCE,capture_output=True,text=True,timeout=90)
    assert result.returncode==0,result.stderr
    assert (tmp_path/'jxl-source.png').stat().st_size>64*1024**2
    data=json.loads((tmp_path/'preview-source.json').read_text())
    assert (data['width'],data['height'])==(4800,4800)
    assert dimensions(tmp_path/'preview-source.png')[0]**2<=8000000
    assert digest(tmp_path/'original')==before


def test_huge_malformed_dimensions_fail_in_bounded_child_without_published_output(tmp_path):
    directory = tmp_path / 'invalid-photo'
    directory.mkdir()

    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))

    data = (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', 1000000000, 1000000000, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00')) + chunk(b'IEND', b''))
    original = directory / 'original'
    original.write_bytes(data)
    result = decode(directory)
    assert result.returncode != 0
    assert original.read_bytes() == data
    assert sorted(path.name for path in directory.iterdir()) == ['original']
