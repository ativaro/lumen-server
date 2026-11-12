import base64
import io
import subprocess


def test_real_heic_returns_bounded_jpeg_without_requiring_ocr(tmp_path,monkeypatch):
    from PIL import Image
    from server.resource_text import read_portion
    source=tmp_path/'source.heic'
    subprocess.run(['/usr/bin/convert','-limit','thread','2','-size','32x24','xc:#d72a20','heic:'+str(source)],check=True,capture_output=True,timeout=20)
    original=source.read_bytes()
    result=read_portion(io.BytesIO(original),'image',page=1)
    image=result['_image'];pixels=base64.b64decode(image['data'],validate=True)
    assert image['mime_type']=='image/jpeg' and len(pixels)<=90000
    with Image.open(io.BytesIO(pixels)) as decoded:assert decoded.size==(32,24)
    assert source.read_bytes()==original
