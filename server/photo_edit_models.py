"""Approved local image model candidates, pinned to the exact upstream bytes."""

MODEL_FILES = {
    "u2net.pth": "10025a17f49cd3208afc342b589890e402ee63123d6f2d289a4a0903695cce58",
    "realesr-general-x4v3.pth": "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
    "realesr-general-wdn-x4v3.pth": "1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca",
}


def root():
    import os
    from pathlib import Path

    return Path(os.getenv("LUMEN_PHOTO_EDIT_MODELS", "/opt/photo-edit-models")).resolve()


def ready():
    import os
    from pathlib import Path

    # Read here, so the sandboxed inference helper never imports the server's task modules.
    python = os.getenv("LUMEN_PHOTO_AI_PYTHON", "/opt/photo-ai/bin/python")
    return Path(python).is_file() and all((root() / name).is_file() for name in MODEL_FILES)
