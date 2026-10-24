"""Decoder imports precede the fence; metadata/pixels and weights stay inside it."""
import os
import sys
from types import SimpleNamespace

import pytest

from server import photo_decode, photo_inference, photo_models, sandbox
from server.photo_formats import ALIASES, RAW_MIMES


@pytest.mark.parametrize('mime', sorted(RAW_MIMES) + ['image/dng', 'image/x-dng', 'image/x-fujifilm-raf', 'image/jpeg', 'image/png', 'image/heic', 'image/jxl'])
def test_native_raw_import_precedes_fence_and_image_read(tmp_path, monkeypatch, mime):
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
    real_import = photo_inference.importlib.import_module
    def load(name, *args, **kwargs):
        if name=='rawpy':
            assert not events
            events.append('rawpy')
            return SimpleNamespace()
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(photo_inference.importlib, 'import_module', load)
    class PixelsReached(Exception):
        pass
    def working(path, actual_mime):
        assert path==tmp_path/'original' and actual_mime==ALIASES.get(mime, mime)
        assert events[-1]=='restrict'
        events.append('pixels')
        raise PixelsReached
    monkeypatch.setattr(photo_decode, 'working_image', working)
    with pytest.raises(PixelsReached):
        photo_inference.run(str(tmp_path), str(tmp_path/'models'), str(os.getppid()), mime)
    expected = ['rawpy'] if ALIASES.get(mime, mime) in RAW_MIMES else []
    assert events==expected+['restrict', 'pixels']
