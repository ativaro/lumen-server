"""Concrete private owners and real project materials for Photos ACL fixtures."""
from uuid import UUID,uuid4
from pathlib import Path
from tempfile import TemporaryDirectory
import pytest
from database import DataOwner
from database import connection


# The Photos inputs the tests expect; the registry itself is rust/src/photo_catalog.rs.
FORMATS = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".webp": "image/webp", ".heic": "image/heic", ".heif": "image/heif",
    ".avif": "image/avif", ".jxl": "image/jxl",
    ".dng": "image/x-adobe-dng", ".cr2": "image/x-canon-cr2", ".cr3": "image/x-canon-cr3",
    ".nef": "image/x-nikon-nef", ".arw": "image/x-sony-arw", ".raf": "image/x-fuji-raf",
    ".orf": "image/x-olympus-orf", ".rw2": "image/x-panasonic-rw2",
    ".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
    ".webm": "video/webm", ".avi": "video/x-msvideo", ".mkv": "video/x-matroska",
}
ALIASES = {"image/x-ms-bmp": "image/bmp", "image/x-tiff": "image/tiff",
           "image/dng": "image/x-adobe-dng", "image/x-dng": "image/x-adobe-dng",
           "image/x-fujifilm-raf": "image/x-fuji-raf", "video/x-m4v": "video/mp4"}


def raster(directory, mime, mode='preview', timeout=90):
    """The worker's own raster step (photo_codec.rs): `photo-raster` behind `lumen-backend isolate`."""
    import json
    import os
    import subprocess
    from native_worker import binary
    program = str(binary())
    spec = dict(root=str(directory), binary=program, argv=[program, 'photo-raster', str(directory), mime, mode],
                env={'HOME': str(directory), 'TMPDIR': str(directory), 'LANG': 'C.UTF-8', 'OMP_NUM_THREADS': '2'},
                parent=os.getpid(), chdir=True, limits=dict(memory=2 << 30, file=512 << 20, cpu=60))
    return subprocess.run([program, 'isolate', json.dumps(spec)], capture_output=True, text=True, timeout=timeout)


def codec(directory, kind, mime, timeout=120):
    """One whole codec run (`photo-codec`) as the worker starts it; returns the finished process."""
    import os
    import subprocess
    from native_worker import binary
    media = os.environ.get('LUMEN_PHOTO_BIN', Path(__file__).resolve().parents[1] / 'media-tools/.test-lumen-media')
    env = {'LUMEN_PHOTO_BIN': str(media)}
    return subprocess.run([str(binary()), 'photo-codec', str(directory), str(os.getpid()), kind, mime],
                          env=env, capture_output=True, text=True, timeout=timeout)


@pytest.fixture
def system_data():
    with TemporaryDirectory(prefix='lumen-photo-system-',dir='/tmp') as root:
        yield Path(root)


def private_owner(user):
    return DataOwner(UUID(str(user['id'])))


def shared_library(owner,guest=None,*,role='reader'):
    user=owner.get('/api/me').json()['user']
    created=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Photo project'})
    assert created.status_code==200,created.text
    project=created.json();target=DataOwner(UUID(user['id']),UUID(project['id']))
    if guest is not None:set_role(owner,target,guest,role)
    return target


def set_role(owner,target,guest,role):
    project=owner.get('/api/project-collections/'+str(target.project_id))
    assert project.status_code==200,project.text
    changed=owner.put('/api/project-collections/'+str(target.project_id)+'/members',
        json={'email':guest['email'],'role':role,'revision':project.json()['project']['revision']})
    assert changed.status_code==200,changed.text


def revoke(target,guest):
    assert target.project_id is not None
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(target.project_id,guest['id']))


def project_folder(client,target,name='Photos'):
    """Seed an existing project material; nested folders/uploads use its real resource ID."""
    identity=uuid4();user=client.get('/api/me').json()['user']
    assert target.project_id is not None and target.user_id==UUID(user['id'])
    with connection(user['id']) as db:
        db.execute('INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,%s)',(identity,target,name))
    return next(row for row in client.get('/api/file-folders').json() if row['id']==str(identity))


def project_album(client,target,title):
    identity=uuid4();user=client.get('/api/me').json()['user']
    assert target.project_id is not None
    with connection(user['id']) as db:
        db.execute('INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,%s)',(identity,target,title))
    response=client.get('/api/photos/albums/'+str(identity));assert response.status_code==200,response.text
    return response.json()


def seed_previews(db, task, processed):
    """Seed opaque transfer fixtures; actual publication is tested with durable native jobs."""
    import hashlib
    import io
    from psycopg.types.json import Jsonb
    from object_store import Objects,target
    destination=target(category='photos');ids=[]
    for kind in ('thumbnail','preview'):
        identity=uuid4();payload=processed['images'][kind]
        Objects(destination).put(str(identity),io.BytesIO(payload))
        db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES(%s,%s,%s,%s,'image/webp',%s,%s,%s,%s,'photo_preview',%s)",
                   (identity,task['data_owner'],task['actor_id'],kind+'.webp',len(payload),hashlib.sha256(payload).hexdigest(),identity,destination['id'],task['media_file']))
        ids.append(identity)
    metadata=processed['metadata']
    db.execute("INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,metadata,processor_version) VALUES(%s,%s,%s,%s,%s,%s,%s,1) ON CONFLICT(file_id) DO UPDATE SET thumbnail_id=excluded.thumbnail_id,preview_id=excluded.preview_id,width=excluded.width,height=excluded.height,metadata=excluded.metadata,processed_at=now()",
               (task['media_file'],task['data_owner'],*ids,metadata['width'],metadata['height'],Jsonb(metadata)))


def running_photo(client, source, kind='photo_process'):
    route=('/api/photos/discover/analyze/' + source['id'] if kind=='photo_analyze'
           else '/api/photos/'+source['id']+'/process')
    task=client.post(route,json={'request_id':str(uuid4())});assert task.status_code==200,task.text
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",(task.json()['id'],)).fetchone()


# The files `lumen-photo-ai` reads; the native API checks their presence.
ANALYSIS_MODELS = ('shape_predictor_5_face_landmarks.dat', 'dlib_face_recognition_resnet_model_v1.dat',
                   'siglip2-vision.onnx', 'siglip2.json')


def installed_photo_tools(monkeypatch, root):
    """Present photo tools for request-only contracts; the native API checks their files, not their output."""
    tool = Path(root) / 'photo-tool'
    tool.write_text('#!/bin/sh\nexit 1\n')
    tool.chmod(0o700)
    models = Path(root) / 'photo-models'
    models.mkdir(exist_ok=True)
    for name in ANALYSIS_MODELS:
        (models / name).touch()
    for key, value in (('LUMEN_PHOTO_BIN', tool), ('LUMEN_PHOTO_OCR_BIN', tool), ('LUMEN_PHOTO_AI_BIN', tool),
                       ('LUMEN_ONNX_RUNTIME', tool), ('LUMEN_PHOTO_MODELS', models)):
        monkeypatch.setenv(key, str(value))


def analysis_runtime(monkeypatch, root, result=None):
    """A stand-in for `lumen-photo-ai` that reports `result` for every photo; no model runs."""
    import json
    runtime = Path(root) / ('analysis-' + uuid4().hex)
    # The codec starts it behind `isolate` as `<program> analysis <dir> <models>` and keeps its output.
    unit = {"vector": [1] + [0]*767}
    payload = json.dumps({**unit, **(result or {"faces": [], "categories": []})})
    runtime.write_text(f"""#!/bin/sh
if [ "$1" = stream ]; then
    while read -r receipt mode; do
        if [ "$mode" = vector ]; then echo "$receipt" '{json.dumps(unit)}'
        else echo "$receipt" '{payload}'; fi
    done
else
    printf '%s' '{payload}'
fi
""")
    runtime.chmod(0o700)
    models = Path(root) / 'photo-models'
    models.mkdir(exist_ok=True)
    for name in ANALYSIS_MODELS:
        (models / name).touch()
    monkeypatch.setenv('LUMEN_PHOTO_AI_BIN', str(runtime))
    monkeypatch.setenv('LUMEN_ONNX_RUNTIME', str(runtime))
    monkeypatch.setenv('LUMEN_PHOTO_MODELS', str(models))


# The files `lumen-photo-ai edit` reads.
EDIT_MODELS = ('birefnet-lite.onnx', 'realesr.onnx', 'edit.json')
# The upstream model files and checkpoints whose names and checksums `lumen-photo-ai edit` reports.
CHECKPOINTS = {
    'cutout': {'birefnet-lite-source.onnx': '5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333'},
    'upscale': {'realesr-general-x4v3.pth': '8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292',
                'realesr-general-wdn-x4v3.pth': '1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca'},
}


def edit_runtime(monkeypatch, root, models=None):
    """A stand-in for `lumen-photo-ai edit` that keeps the raster as the variant and reports `models` (by default
    the checkpoints of the recipe's operation); no model runs."""
    import json
    runtime = Path(root) / ('edit-' + uuid4().hex)
    report = {name: json.dumps(models or CHECKPOINTS[name]) for name in ('cutout', 'upscale')}
    runtime.write_text('#!/bin/sh\n'
                       'cp "$2/edit-source.png" "$2/variant.png"\n'
                       'size=$(od -An -tu1 -j16 -N8 "$2/variant.png")\n'
                       'set -- $size\n'
                       'width=$(( $1 * 16777216 + $2 * 65536 + $3 * 256 + $4 ))\n'
                       'height=$(( $5 * 16777216 + $6 * 65536 + $7 * 256 + $8 ))\n'
                       'case "$(cat recipe.json)" in *cutout*) operation=cutout models=\'' + report['cutout'] + '\' ;;\n'
                       '  *restore*) operation=restore models=\'' + report['upscale'] + '\' ;;\n'
                       '  *) operation=upscale models=\'' + report['upscale'] + '\' ;; esac\n'
                       'printf \'{"operation": "%s", "models": %s, "width": %s, "height": %s}\' '
                       '"$operation" "$models" "$width" "$height"\n')
    runtime.chmod(0o700)
    folder = Path(root) / 'photo-edit-models'
    folder.mkdir(exist_ok=True)
    for name in EDIT_MODELS:
        (folder / name).touch()
    monkeypatch.setenv('LUMEN_PHOTO_AI_BIN', str(runtime))
    monkeypatch.setenv('LUMEN_ONNX_RUNTIME', str(runtime))
    monkeypatch.setenv('LUMEN_PHOTO_EDIT_MODELS', str(folder))


def while_decoding(monkeypatch, root, task_id, action=lambda: None, *, stage='decoder'):
    """Run the native body for one photo task with a decoder (or, with stage='analysis', an analysis
    program) that never finishes and perform `action` while it waits. The body rechecks consent and
    the original all along, so a withdrawn one ends the run. Returns the held process id."""
    import concurrent.futures
    import os
    import time
    import native_worker
    variable = 'LUMEN_PHOTO_BIN' if stage == 'decoder' else 'LUMEN_PHOTO_AI_BIN'
    previous = os.environ.get(variable)
    held = Path(root) / ('held-' + uuid4().hex)
    if stage != 'decoder':
        analysis_runtime(monkeypatch, root)
    # Both programs get the job folder as their second argument.
    held.write_text('#!/bin/sh\necho $$ > "$2/held.pid"\nexec /usr/bin/sleep 60\n')
    held.chmod(0o700)
    monkeypatch.setenv(variable, str(held))
    jobs = Path(os.environ['LUMEN_DATA']) / 'photo-jobs'
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        run = pool.submit(native_worker.execute, task_id)
        deadline = time.monotonic() + 20
        while True:
            markers = [path for path in jobs.glob(str(task_id) + '-*/held.pid') if path.read_text().strip()]
            if markers:
                break
            assert not run.done() and time.monotonic() < deadline, 'The held step was not started'
            time.sleep(0.02)
        pid = int(markers[0].read_text())
        action()
        run.result(timeout=30)
    if previous is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, previous)
    return pid
