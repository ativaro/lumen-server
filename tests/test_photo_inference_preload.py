"""The fence precedes the pixels: the photo AI reads its raster only inside the sandbox."""
import os
import sys
from types import SimpleNamespace

import pytest

from server import photo_inference, photo_models, sandbox


def test_fence_precedes_image_read(tmp_path, monkeypatch):
    events = []
    for name in ('dlib', 'numpy', 'open_clip'):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(set_num_threads=lambda _: None,
                                                            set_num_interop_threads=lambda _: None))
    monkeypatch.setattr(photo_inference.ctypes, 'CDLL', lambda *_: SimpleNamespace(prctl=lambda *_: 0))
    monkeypatch.setattr(photo_inference.resource, 'setrlimit', lambda *_: None)
    monkeypatch.setattr(photo_models, 'MODEL_FILES', {})
    def restrict(*args, **kwargs):
        assert kwargs['network'] is False
        events.append('restrict')
    monkeypatch.setattr(sandbox, 'restrict', restrict)
    class PixelsReached(Exception):
        pass
    def working(path):
        # The raster of the native step (photo_raster.rs), never the original.
        assert path == tmp_path / 'analysis-source.png'
        assert events[-1] == 'restrict'
        events.append('pixels')
        raise PixelsReached
    from PIL import Image
    monkeypatch.setattr(Image, 'open', working)
    with pytest.raises(PixelsReached):
        photo_inference.run(str(tmp_path), str(tmp_path / 'models'), str(os.getppid()))
    assert events == ['restrict', 'pixels']
    # No decoder of its own: the photo AI neither decodes originals nor loads camera codecs.
    source = open(photo_inference.__file__).read()
    assert not [name for name in ('rawpy', 'photo_decode', 'photo_formats') if name in source]
