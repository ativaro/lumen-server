"""Photo job admission reuses the native library and recipe contract; no model runs here."""
import sys
import os
from pathlib import Path
from uuid import uuid4

import pytest

from photo_fixtures import private_owner
import task_oracle as jobs
from database import DataOwner
from database import connection
from test_auth import account
from test_photos import upload
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body


@pytest.fixture
def configured(request,monkeypatch,tmp_path):
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path/"data"))
    # Availability fixture only: an accidental inference invocation must fail.
    binary=tmp_path/"no-inference"
    binary.write_text("#!/bin/sh\nexit 77\n")
    binary.chmod(0o700)
    monkeypatch.setenv("LUMEN_PHOTO_BIN",str(binary))
    monkeypatch.setenv("LUMEN_PHOTO_OCR_BIN",str(binary))
    monkeypatch.setenv("LUMEN_PHOTO_AI_PYTHON",sys.executable)
    monkeypatch.setenv("LUMEN_PHOTO_AI_BIN",str(binary))
    monkeypatch.setenv("LUMEN_ONNX_RUNTIME",str(binary))
    for variable,names in [("LUMEN_PHOTO_MODELS",["shape_predictor_5_face_landmarks.dat","dlib_face_recognition_resnet_model_v1.dat","clip-image.onnx","clip.json"]),("LUMEN_PHOTO_EDIT_MODELS",["u2net.pth","realesr-general-x4v3.pth","realesr-general-wdn-x4v3.pth"])]:
        root=tmp_path/variable
        root.mkdir()
        for name in names:
            (root/name).touch()
        monkeypatch.setenv(variable,str(root))
    return request.getfixturevalue("rust_server")


@pytest.mark.parametrize("kind",["photo_process","photo_analyze","photo_ocr","photo_edit"])
def test_native_photo_task_uses_source_owner_and_exact_recipe_hash(configured,kind):
    owner,user=account()
    photo=upload(owner,private_owner(user))
    request=body(kind=kind,media_file=photo["id"],**({"photo_recipe":{"brightness":10}} if kind=="photo_edit" else {}))
    response=configured.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    expected=jobs.NewTask(**request,data_owner=DataOwner(user["id"],None))
    assert response.json()["request_hash"]==jobs.request_fingerprint(expected)
    assert response.json()["media_file"]==photo["id"] and not response.json()["tools_enabled"]
    assert configured.post("/api/tasks",headers=auth(owner),json=request).json()["id"]==response.json()["id"]
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s",(response.json()["id"],)).fetchone()["n"]==1


def test_native_photo_task_cannot_mix_sources_or_access_foreign_photo(configured):
    owner,user=account()
    photo=upload(owner,private_owner(user))
    other,_=account()
    assert configured.post("/api/tasks",headers=auth(other),json=body(kind="photo_process",media_file=photo["id"])).status_code==404
    for extra in ({"context_ids":[str(uuid4())]},{"parent_id":str(uuid4())},{"model":"fixture/one"},{"service_ids":[str(uuid4())]}):
        response=configured.post("/api/tasks",headers=auth(owner),json=body(kind="photo_process",media_file=photo["id"],**extra))
        assert response.status_code==400,response.text


def test_native_mobile_photo_task_requires_photos_area(configured):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device=paired_mobile()
    photo=upload(owner,private_owner(user))
    response=configured.post("/api/tasks",headers=auth(mobile),json=body(kind="photo_process",media_file=photo["id"]))
    assert response.status_code==200,response.text
    path="/api/devices/"+str(device)+"/data-access"
    current=owner.get(path).json()
    assert owner.put(path,json={"revision":current["revision"],"areas":["tasks"]}).status_code==200
    denied=configured.post("/api/tasks",headers=auth(mobile),json=body(kind="photo_process",media_file=photo["id"]))
    assert denied.status_code==403,denied.text


def test_native_photo_analysis_missing_model_does_not_queue(configured):
    owner,user=account()
    photo=upload(owner,private_owner(user))
    Path(os.environ["LUMEN_PHOTO_MODELS"],"clip-image.onnx").unlink()
    response=configured.post("/api/tasks",headers=auth(owner),json=body(kind="photo_analyze",media_file=photo["id"]))
    assert response.status_code==503,response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s",(user["id"],)).fetchone()["n"]==0


def test_native_read_only_photo_share_cannot_start_mutation(configured):
    from test_drive_sharing import grant
    owner,user=account()
    photo=upload(owner,private_owner(user))
    guest,other=account()
    grant(owner,photo,other)
    response=configured.post("/api/tasks",headers=auth(guest),json=body(kind="photo_process",media_file=photo["id"]))
    assert response.status_code in (403,404),response.text
