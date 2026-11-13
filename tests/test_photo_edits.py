from photo_fixtures import private_owner
import struct
from uuid import uuid4
import pytest

from test_auth import account
from test_photos import png, upload
from server.task_execution import execute
from server.db import connection


def test_new_adjustments_preserve_zero_recipe_hash_and_validate_combinations(monkeypatch, tmp_path):
    from server.photo_recipe import Recipe
    from pydantic import ValidationError

    assert Recipe().stored() == {"rotation": 0, "x": 0, "y": 0, "width": 100, "height": 100,
                                 "brightness": 0, "contrast": 0, "saturation": 0}
    for invalid in ({"warmth": 51}, {"straighten": 16}, {"operation": "cutout", "warmth": 1},
                    {"operation": "restore", "flip_horizontal": True}):
        with pytest.raises(ValidationError):
            Recipe(**invalid)
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = upload(owner, private_owner(user))
    caps = owner.get("/api/photos/editing").json()
    assert set(caps["advanced_adjustments"]) == {"warmth", "straighten", "flip_horizontal"}
    recipe = {"warmth": 12, "straighten": 5, "flip_horizontal": True}
    task = owner.post(f"/api/photos/{source['id']}/variants", json={"request_id": str(uuid4()), "recipe": recipe})
    assert task.status_code == 200, task.text
    execute(task.json()["id"])
    done = owner.get("/api/tasks/" + task.json()["id"]).json()
    assert done["state"] == "completed", done.get("error")
    variant = owner.get(f"/api/photos/{source['id']}/variants").json()[0]
    assert all(variant["recipe"][key] == value for key, value in recipe.items())
    assert owner.get("/api/files/" + source["id"] + "/content").content == png()


@pytest.mark.parametrize("mime,extension,dimensions", [
    ("image/heic", "heic", (32, 96)), ("image/x-adobe-dng", "dng", (16, 48)),
])
def test_still_edit_normalizes_source_and_preserves_original(monkeypatch, tmp_path, mime, extension, dimensions):
    from test_photos import configure
    from test_photo_formats import make_still

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user = account()
    folder = configure(owner, private_owner(user))
    fixture = tmp_path / ("original." + extension)
    if extension == "dng":
        from photo_raw_fixture import dng
        fixture.write_bytes(dng())
    else:
        make_still(fixture, "HEIF")
    before = fixture.read_bytes()
    source = owner.post("/api/files", data={"folder": folder, "photos": "true"},
                        files={"file": ("Photo." + extension, before, mime)})
    assert source.status_code == 200, source.text
    identity = source.json()["id"]
    caps = owner.get("/api/photos/editing").json()
    assert mime in caps["supported_mimes"] and caps["working_megapixels"] == 8
    task = owner.post(f"/api/photos/{identity}/variants", json={"request_id": str(uuid4()),
        "recipe": {"rotation": 1, "width": 50}})
    assert task.status_code == 200, task.text
    execute(task.json()["id"])
    done = owner.get("/api/tasks/" + task.json()["id"]).json()
    assert done["state"] == "completed", done.get("error")
    variants = owner.get(f"/api/photos/{identity}/variants").json()
    content = owner.get("/api/files/" + variants[0]["file_id"] + "/content").content
    assert content.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", content[16:24]) == dimensions
    assert owner.get(f"/api/files/{identity}/content").content == before
    assert not list((tmp_path / "data" / "photo-jobs").glob("*"))


def test_edit_keeps_source_recipe_preview_and_task_controls(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    source = upload(owner, private_owner(user))
    route = f"/api/photos/{source['id']}/variants"
    body = {
        "request_id": str(uuid4()),
        "recipe": {"rotation": 1, "width": 50, "brightness": 15, "saturation": -100},
    }
    assert other.post(route, json=body).status_code == 404
    assert other.get(route).status_code == 404
    task = owner.post(route, json=body)
    assert task.status_code == 200, task.text
    assert owner.post(route, json=body).json()["id"] == task.json()["id"]
    execute(task.json()["id"])
    done = owner.get("/api/tasks/" + task.json()["id"]).json()
    assert done["state"] == "completed", done.get("error")
    variants = owner.get(route).json()
    assert len(variants) == 1
    variant = variants[0]
    assert variant["recipe"]["rotation"] == 1 and variant["recipe"]["brightness"] == 15
    content = owner.get("/api/files/" + variant["file_id"] + "/content")
    assert content.status_code == 200
    assert struct.unpack(">II", content.content[16:24]) == (6, 16)
    assert owner.get("/api/photos/" + variant["file_id"] + "/preview").status_code == 200
    assert owner.get("/api/files/" + source["id"] + "/content").content == png()
    assert other.get("/api/photos/" + variant["file_id"] + "/preview").status_code == 404
    rerun = owner.post(
        "/api/tasks/" + done["id"] + "/rerun", json={"revision": done["revision"], "request_id": str(uuid4())}
    )
    assert rerun.status_code == 200, rerun.text
    assert rerun.json()["photo_recipe"] == done["photo_recipe"]
    execute(rerun.json()["id"])
    assert len(owner.get(route).json()) == 2
    assert not list((tmp_path / "photo-jobs").glob("*"))
    invalid = owner.post(route, json={"request_id": str(uuid4()), "recipe": {"x": 90, "width": 20}})
    assert invalid.status_code == 422
    assert (
        owner.post(
            "/api/tasks",
            json={
                "prompt": "bad",
                "kind": "photo_process",
                "media_file": source["id"],
                "photo_recipe": {},
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 400
    )


def test_edit_failure_rolls_back_variant_and_collects_bytes(monkeypatch, tmp_path, isolated_database):

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = upload(owner, private_owner(user))
    route = f"/api/photos/{source['id']}/variants"
    task = owner.post(route, json={"request_id": str(uuid4()), "recipe": {"rotation": 2}}).json()

    with connection() as db:
        db.execute("CREATE FUNCTION photo_edit_failure() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Synthetic preview publication failure'; END $$")
        db.execute("CREATE TRIGGER photo_edit_failure BEFORE INSERT ON photos FOR EACH ROW EXECUTE FUNCTION photo_edit_failure()")
    try:
        execute(task["id"])
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER photo_edit_failure ON photos")
            db.execute("DROP FUNCTION photo_edit_failure()")
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert owner.get(route).json() == []
    assert owner.get("/api/files/" + source["id"] + "/content").content == png()
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM storage_gc").fetchone()["n"] == 3
        assert db.execute("SELECT count(*) AS n FROM files WHERE purpose='user'").fetchone()["n"] == 1


def test_cancelled_and_replaced_sources_cannot_publish_variants(monkeypatch, tmp_path):
    from server import photo_jobs

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = upload(owner, private_owner(user))
    route = f"/api/photos/{source['id']}/variants"
    task = owner.post(route, json={"request_id": str(uuid4()), "recipe": {"rotation": 1}}).json()
    stopped = owner.post(
        "/api/tasks/" + task["id"] + "/cancel",
        json={"revision": task["revision"], "request_id": str(uuid4())},
    )
    assert stopped.status_code == 200, stopped.text
    execute(task["id"])
    assert owner.get(route).json() == []
    newer = owner.post(route, json={"request_id": str(uuid4()), "recipe": {"rotation": 1}}).json()
    process = photo_jobs.process

    def replace_before_publish(task, check, progress):
        result = process(task, check, progress)
        upload(
            owner,
            private_owner(user),
            name=source["name"],
            replaces=source["id"],
            expected_revision=source["revision"],
        )
        return result

    with monkeypatch.context() as patch:
        patch.setattr(photo_jobs, "process", replace_before_publish)
        execute(newer["id"])
    assert owner.get("/api/tasks/" + newer["id"]).json()["state"] == "failed"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photo_variants WHERE source_id=%s", (source["id"],)).fetchone()


def test_local_model_variants_use_real_weights(monkeypatch, tmp_path):
    import os
    import pytest

    if os.getenv("LUMEN_TEST_PHOTO_EDIT_MODELS") != "1":
        pytest.skip("Explicit local-model qualification environment required")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = upload(owner, private_owner(user))
    assert owner.get("/api/photos/editing").json()["models_ready"]
    route = f"/api/photos/{source['id']}/variants"
    for operation in ("cutout", "upscale", "restore"):
        task = owner.post(
            route,
            json={
                "request_id": str(uuid4()),
                "recipe": {"operation": operation, "scale": 2, "strength": 0.5},
            },
        )
        assert task.status_code == 200, task.text
        execute(task.json()["id"])
        done = owner.get("/api/tasks/" + task.json()["id"]).json()
        assert done["state"] == "completed", done.get("error")
        variant = owner.get(route).json()[0]
        assert variant["recipe"]["operation"] == operation and variant["recipe"]["models"]
        content = owner.get("/api/files/" + variant["file_id"] + "/content").content
        assert struct.unpack(">II", content[16:24]) == ((32, 24) if operation == "upscale" else (16, 12))
        assert owner.get("/api/photos/" + variant["file_id"] + "/thumbnail").status_code == 200
    assert owner.get("/api/files/" + source["id"] + "/content").content == png()


def test_model_export_strips_exif_and_preserves_palette_transparency(monkeypatch, tmp_path):
    import json
    import os
    import subprocess
    import pytest

    if os.getenv("LUMEN_TEST_PHOTO_EDIT_MODELS") != "1":
        pytest.skip("Explicit local-model qualification environment required")
    from server.photo_analysis import python

    fixture = tmp_path / "palette.png"
    subprocess.run(
        [
            python(),
            "-c",
            "from PIL import Image; import sys; im=Image.new('P',(16,12),1); im.putpalette([0,0,0,50,130,200]+[0]*762); im.paste(0,(0,0,8,12)); exif=Image.Exif(); exif[271]='Synthetic camera'; exif[34853]={1:'N',2:(47,22,0),3:'E',4:(8,32,0)}; im.save(sys.argv[1],transparency=0,exif=exif)",
            str(fixture),
        ],
        check=True,
    )
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user = account()
    source = upload(owner, private_owner(user), data=fixture.read_bytes())
    route = f"/api/photos/{source['id']}/variants"
    for operation in ("cutout", "upscale", "restore"):
        task = owner.post(route, json={"request_id": str(uuid4()), "recipe": {"operation": operation}}).json()
        execute(task["id"])
        done = owner.get("/api/tasks/" + task["id"]).json()
        assert done["state"] == "completed", done.get("error")
        variant = owner.get(route).json()[0]
        output = tmp_path / (operation + ".png")
        output.write_bytes(owner.get("/api/files/" + variant["file_id"] + "/content").content)
        checked = subprocess.run(
            [
                python(),
                "-c",
                "from PIL import Image; import sys,json; im=Image.open(sys.argv[1]); print(json.dumps({'exif':bool(im.getexif()),'alpha':im.convert('RGBA').getpixel((0,0))[3],'mode':im.mode}))",
                str(output),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(checked.stdout) == {"exif": False, "alpha": 0, "mode": "RGBA"}
    assert owner.get("/api/files/" + source["id"] + "/content").content == fixture.read_bytes()


def test_mask_correction_is_versioned_bounded_and_model_independent(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_PHOTO_EDIT_MODELS", str(tmp_path / "missing-models"))
    owner, user = account()
    stranger, _ = account()
    source = upload(owner, private_owner(user))
    route = f"/api/photos/{source['id']}/variants"
    recipe = {"operation": "mask", "marks": [{"x": 50, "y": 50, "radius": 10, "visible": False}]}
    body = {"request_id": str(uuid4()), "recipe": recipe}
    assert stranger.post(route, json=body).status_code == 404
    task = owner.post(route, json=body)
    assert task.status_code == 200, task.text
    execute(task.json()["id"])
    done = owner.get("/api/tasks/" + task.json()["id"]).json()
    assert done["state"] == "completed", done.get("error")
    variant = owner.get(route).json()[0]
    assert variant["recipe"]["marks"] == recipe["marks"]
    content = owner.get("/api/files/" + variant["file_id"] + "/content").content
    assert content[25] == 6  # PNG RGBA output, not a flattened JPEG.
    assert owner.get("/api/files/" + source["id"] + "/content").content == png()
    second = owner.post(
        f"/api/photos/{variant['file_id']}/variants", json={"request_id": str(uuid4()), "recipe": recipe}
    ).json()
    execute(second["id"])
    assert len(owner.get(route).json()) == 2
    for invalid in (
        {"operation": "mask"},
        {**recipe, "operation": "basic"},
        {**recipe, "marks": recipe["marks"] * 1001},
    ):
        assert owner.post(route, json={"request_id": str(uuid4()), "recipe": invalid}).status_code == 422
