"""Real container inputs, poster frames and a browser playback derivative."""
from photo_fixtures import codec, private_owner
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from database import connection

SOURCE = Path(__file__).resolve().parents[1]
# A Python with Pillow builds the still fixture; the video step under test is the native codec.
DECODER = os.environ.get("LUMEN_TEST_PILLOW_PYTHON", sys.executable)


@pytest.mark.parametrize("container,encoder,mime", [
    ("mp4", "libx264", "video/mp4"), ("mov", "libx264", "video/quicktime"),
    ("matroska", "libx264", "video/x-matroska"), ("webm", "libvpx-vp9", "video/webm"),
    ("avi", "mpeg4", "video/x-msvideo"),
])
def test_real_video_poster_playback_and_original_integrity(tmp_path, container, encoder, mime):
    original = tmp_path / "original"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=160x96:r=10",
                    "-t", "0.5", "-threads", "2", "-c:v", encoder, "-f", container, str(original)],
                   capture_output=True, check=True, timeout=30)
    checksum = hashlib.sha256(original.read_bytes()).hexdigest()
    child = codec(tmp_path, "preview", mime)
    assert child.returncode == 0, child.stdout
    data = json.loads((tmp_path / "preview-source.json").read_text())
    assert data['format'] == 'video' and (data['width'], data['height']) == (160, 96)
    assert data['duration_ms'] > 0
    assert set(data) == {'width', 'height', 'format', 'duration_ms', 'video_codec'}
    assert data['video_codec'] == {'libx264': 'h264', 'libvpx-vp9': 'vp9', 'mpeg4': 'mpeg4'}[encoder]
    assert (tmp_path / "preview-source.png").read_bytes().startswith(b"\x89PNG")
    playback = tmp_path / "playback.mp4"
    report = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
        "-of", "json", str(playback)]))
    assert report['streams'][0]['codec_name'] == 'h264'
    assert hashlib.sha256(original.read_bytes()).hexdigest() == checksum


def test_playlist_cannot_read_another_file(tmp_path):
    (tmp_path / 'original').write_text('#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n')
    child = codec(tmp_path, "preview", "video/mp4", timeout=30)
    assert child.returncode == 10, child.stdout
    assert not (tmp_path / 'playback.mp4').exists()


def test_video_audio_is_retained_as_browser_aac(tmp_path):
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=s=160x96:r=10',
        '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','0.5','-threads','2',
        '-c:v','libx264','-c:a','pcm_s16le','-f','mov',str(tmp_path/'original')],check=True,capture_output=True)
    child=codec(tmp_path,'preview','video/quicktime')
    assert child.returncode==0,child.stdout
    report=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries',
        'stream=codec_name,codec_type','-of','json',str(tmp_path/'playback.mp4')]))
    assert {(s['codec_type'],s['codec_name']) for s in report['streams']}=={('video','h264'),('audio','aac')}


def test_anamorphic_video_keeps_display_aspect_ratio(tmp_path):
    original = tmp_path / 'original'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=720x576:r=10',
                    '-vf', 'setsar=16/15', '-t', '0.2', '-threads', '2', '-c:v', 'mpeg4',
                    '-f', 'avi', str(original)], check=True, capture_output=True)
    child = codec(tmp_path, 'preview', 'video/x-msvideo')
    assert child.returncode == 0, child.stdout
    for name in ('preview-source.png', 'playback.mp4'):
        stream = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
            'stream=width,height,sample_aspect_ratio', '-of', 'json', str(tmp_path/name)]))['streams'][0]
        assert abs(stream['width']/stream['height'] - 4/3) < 0.01, stream
        assert stream.get('sample_aspect_ratio', '1:1') == '1:1'


def test_discover_analyzes_stills_without_video_blocking(monkeypatch, tmp_path):
    from test_auth import account
    from test_photos import configure, upload
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path/'data'))
    client, user = account()
    image = upload(client, private_owner(user))
    folder = configure(client, private_owner(user))
    response = client.post('/api/files', data={'folder':folder,'photos':'true'},
                          files={'file':('Movie.mov', b'not-yet-processed', 'video/quicktime')})
    assert response.status_code == 200, response.text
    view = client.get('/api/photos/discover').json()
    assert view['total'] == 1 and view['pending'] == [image['id']], view


@pytest.mark.parametrize('video_first', [False, True])
def test_video_catalog_playback_ranges_live_pair_and_revocation(monkeypatch, tmp_path, video_first):
    from test_auth import account
    from test_photos import configure, start
    from native_worker import execute
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path / 'data'))
    client, user = account()
    stranger, _ = account()
    folder = configure(client, private_owner(user))
    movie = tmp_path / 'movie.mov'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x96:r=10',
                    '-t', '0.5', '-threads', '2', '-c:v', 'libx264', str(movie)], check=True, capture_output=True)
    still = subprocess.check_output([DECODER, '-c',
        "import sys;from PIL import Image;Image.new('RGB',(96,64)).save(sys.stdout.buffer,format='JPEG')"])
    inputs = [('Capture.jpg', still, 'image/jpeg'), ('Capture.MOV', movie.read_bytes(), 'video/quicktime')]
    uploaded = {}
    for name, content, mime in (reversed(inputs) if video_first else inputs):
        response = client.post('/api/files', data={'folder':folder,'photos':'true'}, files={'file':(name,content,mime)})
        assert response.status_code == 200, response.text
        uploaded[mime] = response.json()
    image, video = uploaded['image/jpeg'], uploaded['video/quicktime']
    detail = client.get('/api/photos/' + image['id']).json()
    assert detail['live_video_id'] == video['id']
    task = start(client, video).json()
    execute(task['id'])
    finished = client.get('/api/tasks/' + task['id']).json()
    assert finished['state'] == 'completed', finished
    assert client.get('/api/photos/' + video['id']).json()['metadata']['playback_id']
    route = '/api/photos/' + video['id'] + '/playback'
    response = client.get(route, headers={'Range':'bytes=0-31'})
    assert response.status_code == 206 and len(response.content) == 32
    assert response.headers['content-type'] == 'video/mp4'
    assert response.headers['content-range'].startswith('bytes 0-31/')
    assert response.content[4:8] == b'ftyp'
    assert stranger.get(route).status_code == 404
    from test_drive_sharing import endpoint, grant
    reader, who = account()
    access = grant(client, {"id": folder, "revision": 1}, who, "folder")
    assert reader.get('/api/photos/' + image['id']).json()['live_video_id'] == video['id']
    assert reader.get(route, headers={'Range':'bytes=0-31'}).content == response.content
    client.delete(endpoint("folder", folder) + "/" + access["id"], params={"revision": 1}).raise_for_status()
    assert reader.get(route, headers={'Range':'bytes=0-31'}).status_code == 404
    assert client.get('/api/files/' + video['id'] + '/content').content == movie.read_bytes()
    # A trashed video leaves the pair and its playback.
    with connection() as db:
        db.execute('UPDATE files SET trashed=true WHERE id=%s', (video['id'],))
    assert client.get('/api/photos/' + image['id']).json()['live_video_id'] is None
    assert client.get(route).status_code == 404
