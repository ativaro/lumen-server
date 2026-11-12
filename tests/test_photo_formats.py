"""One supported format must work across selection, ingestion and preview."""
from photo_fixtures import private_owner
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest


SOURCE = Path(__file__).resolve().parents[1]
DECODER = os.environ.get("LUMEN_PHOTO_AI_PYTHON", "/usr/bin/python")


@pytest.mark.parametrize("extension,mime", [
    ("jpg", "image/jpeg"), ("png", "image/png"), ("gif", "image/gif"),
    ("bmp", "image/bmp"), ("tif", "image/tiff"), ("webp", "image/webp"),
    ("heic", "image/heic"), ("heif", "image/heif"), ("avif", "image/avif"),
    ("jxl", "image/jxl"), ("dng", "image/x-adobe-dng"),
    ("cr2", "image/x-canon-cr2"), ("cr3", "image/x-canon-cr3"),
    ("nef", "image/x-nikon-nef"), ("arw", "image/x-sony-arw"),
    ("raf", "image/x-fuji-raf"), ("orf", "image/x-olympus-orf"),
    ("rw2", "image/x-panasonic-rw2"), ("mp4", "video/mp4"),
    ("mov", "video/quicktime"), ("m4v", "video/mp4"),
    ("webm", "video/webm"), ("avi", "video/x-msvideo"), ("mkv", "video/x-matroska"),
])
def test_shared_format_registry(extension, mime):
    from server.photo_formats import FORMATS, normalize_mime, MIMES
    assert FORMATS["." + extension] == mime
    assert normalize_mime("Photo." + extension.upper(), "application/octet-stream") == mime
    assert mime in MIMES


def make_still(original, format):
    make = '''from PIL import Image
import sys,subprocess
if sys.argv[2] in ('JXL','HEIF'):
 Image.new('RGB',(96,64),(30,95,160)).save(sys.argv[1]+'.png',format='PNG')
 if sys.argv[2]=='JXL':subprocess.run(['/usr/bin/cjxl',sys.argv[1]+'.png',sys.argv[1],'--num_threads=2'],check=True)
 else:subprocess.run(['/usr/bin/convert','-limit','thread','2',sys.argv[1]+'.png','heic:'+sys.argv[1]],check=True)
else:Image.new('RGB',(96,64),(30,95,160)).save(sys.argv[1],format=sys.argv[2])
'''
    subprocess.run([DECODER, "-c", make, str(original), format], check=True, capture_output=True)


@pytest.mark.parametrize("format,extension,mime", [
    ("JPEG", "jpg", "image/jpeg"), ("PNG", "png", "image/png"),
    ("GIF", "gif", "image/gif"), ("BMP", "bmp", "image/bmp"),
    ("TIFF", "tiff", "image/tiff"), ("WEBP", "webp", "image/webp"),
    ("HEIF", "heic", "image/heic"), ("AVIF", "avif", "image/avif"),
    ("JXL", "jxl", "image/jxl"),
])
def test_real_still_preview_preserves_original(tmp_path, format, extension, mime):
    directory = tmp_path / extension
    directory.mkdir()
    original = directory / "original"
    make_still(original, format)
    checksum = hashlib.sha256(original.read_bytes()).hexdigest()
    result = subprocess.run([DECODER, "-m", "server.photo_decode", str(directory),
                             str(os.getpid()), mime], cwd=SOURCE,
                            env={"LANG": "C.UTF-8", "OMP_NUM_THREADS": "1"},
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr.decode()
    binary=Path(os.getenv('LUMEN_PHOTO_BIN',str(SOURCE/'media-tools/.test-lumen-media')))
    result = subprocess.run([str(binary), str(original), str(directory)], capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout
    metadata = json.loads(result.stdout)
    assert (metadata["width"], metadata["height"]) == (96, 64)
    assert (directory / "preview.jpg").read_bytes().startswith(b"\xff\xd8")
    assert hashlib.sha256(original.read_bytes()).hexdigest() == checksum


def test_unsupported_name_is_not_silently_accepted():
    from server.photo_formats import normalize_mime
    assert normalize_mime("page.html", "text/html") is None
    assert normalize_mime("photo.heic", "text/html") is None


def test_edit_raster_bounds_large_oriented_input_and_drops_source_tags(tmp_path):
    script = '''from PIL import Image,ImageCms
from pathlib import Path
import sys
root=Path(sys.argv[1]);exif=Image.Exif();exif[274]=6;exif[271]='Synthetic camera'
Image.new('RGB',(6000,4000),(40,90,160)).save(root/'original',format='JPEG',exif=exif,icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())
'''
    subprocess.run([DECODER, "-c", script, str(tmp_path)], check=True, capture_output=True)
    before = hashlib.sha256((tmp_path / "original").read_bytes()).hexdigest()
    decoded = subprocess.run([DECODER, "-m", "server.photo_decode", str(tmp_path), str(os.getpid()), "image/jpeg", "edit"],
                             cwd=SOURCE, capture_output=True, timeout=90)
    assert decoded.returncode == 0, decoded.stderr.decode()
    metadata = json.loads((tmp_path / "edit-source.json").read_text())
    assert (metadata["width"], metadata["height"]) == (4000, 6000)
    raster = tmp_path / "edit-source.png"
    width, height = __import__("struct").unpack(">II", raster.read_bytes()[16:24])
    assert width < height and width * height <= 8_000_000
    assert b"iCCP" not in raster.read_bytes() and b"eXIf" not in raster.read_bytes()
    assert not (tmp_path / "preview-source.json").exists()
    assert hashlib.sha256((tmp_path / "original").read_bytes()).hexdigest() == before


def test_raw_alias_edit_raster_loads_native_decoder_before_sandbox(tmp_path):
    from photo_raw_fixture import dng
    (tmp_path / "original").write_bytes(dng())
    decoded = subprocess.run([DECODER, "-m", "server.photo_decode", str(tmp_path), str(os.getpid()), "image/dng", "edit"],
                             cwd=SOURCE, capture_output=True, timeout=90)
    assert decoded.returncode == 0, decoded.stderr.decode()
    assert (tmp_path / "edit-source.png").is_file()


@pytest.mark.parametrize("tag,profile,success", [("gamma", False, False), ("chromaticity", False, False), ("gamma", True, True), ("standard", False, True)])
def test_edit_never_drops_unqualified_color_interpretation(tmp_path, tag, profile, success):
    script = '''from PIL import Image,ImageCms,PngImagePlugin
from pathlib import Path
import sys,struct
info=PngImagePlugin.PngInfo()
if sys.argv[2]=='chromaticity':info.add(b'cHRM',struct.pack('>8I',31270,32900,64000,33000,30000,60000,15000,6000))
else:info.add(b'gAMA',struct.pack('>I',45455 if sys.argv[2]=='standard' else 100000))
kwargs={'icc_profile':ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()} if sys.argv[3]=='True' else {}
Image.new('RGB',(16,16),(128,128,128)).save(Path(sys.argv[1])/'original',format='PNG',pnginfo=info,**kwargs)
'''
    subprocess.run([DECODER, "-c", script, str(tmp_path), tag, str(profile)], check=True, capture_output=True)
    before = (tmp_path / "original").read_bytes()
    result = subprocess.run([DECODER, "-m", "server.photo_decode", str(tmp_path), str(os.getpid()), "image/png", "edit"], cwd=SOURCE, capture_output=True, timeout=90)
    assert (result.returncode == 0) is success, result.stderr.decode()
    assert (tmp_path / "edit-source.png").exists() is success
    assert (tmp_path / "original").read_bytes() == before


def test_16_bit_tiff_preserves_gray_levels(tmp_path):
    script='''from PIL import Image
from server.photo_decode import working_image
from pathlib import Path
import sys
path=Path(sys.argv[1])/'original'
Image.frombytes('I;16',(3,1),bytes([0,0,0,128,255,255])).save(path,format='TIFF')
image,_=working_image(path,'image/tiff')
values=[image.getpixel((x,0))[0] for x in range(3)]
assert values[0]==0 and 100<values[1]<160 and values[2]==255,values
'''
    result=subprocess.run([DECODER,'-c',script,str(tmp_path)],cwd=SOURCE,capture_output=True)
    assert result.returncode==0,result.stderr.decode()


@pytest.mark.parametrize('mode,profile', [('CMYK','default_cmyk'),('LA','sgray')])
def test_tiff_uses_its_profile_before_rgb_conversion(tmp_path, mode, profile):
    script = '''from PIL import Image
from server.photo_decode import working_image
from pathlib import Path
import sys
path=Path(sys.argv[1])/'original'
profile=Path('/usr/share/ghostscript/iccprofiles/'+sys.argv[3]+'.icc').read_bytes()
mode=sys.argv[2]
Image.new(mode,(96,64),(0,120,180,0) if mode=='CMYK' else (120,80)).save(path,format='TIFF',icc_profile=profile)
image,metadata=working_image(path,'image/tiff')
assert image.mode==('RGBA' if mode=='LA' else 'RGB') and image.size==(96,64)
if mode=='LA':assert image.getchannel('A').getextrema()==(80,80)
'''
    result = subprocess.run([DECODER, '-c', script, str(tmp_path), mode, profile], cwd=SOURCE, capture_output=True)
    assert result.returncode == 0, result.stderr.decode()


@pytest.mark.parametrize('format,extension,mime', [
    ('GIF','gif','image/gif'),('BMP','bmp','image/bmp'),('TIFF','tiff','image/tiff'),
    ('WEBP','webp','image/webp'),('HEIF','heic','image/heic'),('AVIF','avif','image/avif'),('JXL','jxl','image/jxl'),
])
def test_upload_catalog_and_worker_render_the_actual_format(monkeypatch,tmp_path,format,extension,mime):
    from test_auth import account
    from test_photos import configure,start
    from server.task_execution import execute
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'data'))
    client, user = account()
    folder = configure(client, private_owner(user))
    original = tmp_path / 'original'
    make_still(original, format)
    data = original.read_bytes()
    response=client.post('/api/files',data={'folder':folder,'photos':'true'},
        files={'file':('Photo.'+extension,data,'application/octet-stream')})
    assert response.status_code==200,response.text
    photo = response.json()
    assert photo['mime'] == mime
    task = start(client, photo).json()
    execute(task['id'])
    state = client.get('/api/tasks/' + task['id']).json()
    assert state['state'] == 'completed', state
    detail = client.get('/api/photos/' + photo['id']).json()
    assert detail['ready']
    from io import BytesIO
    from PIL import Image
    preview = client.get('/api/photos/'+photo['id']+'/preview')
    assert preview.status_code == 200 and preview.headers['content-type'] == 'image/webp'
    with Image.open(BytesIO(preview.content)) as image:
        image.load()
        assert image.format == 'WEBP' and image.size == (96, 64)
    assert client.get('/api/files/'+photo['id']+'/content').content==data
