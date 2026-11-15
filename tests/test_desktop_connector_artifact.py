"""The standalone SDK is a pinned Desktop artifact, with no second authored transport."""
import json
from pathlib import Path
import runpy
import shutil

import pytest

ROOT=Path(__file__).resolve().parents[1]
payload=runpy.run_path(str(ROOT/'desktop/install.py'))['connector_payload']


def test_pinned_connector_payload_is_exact_and_complete():
    assert set(payload())=={'lumen_connect.py','lumen_connect_gui.py'}


@pytest.mark.parametrize('change',['bytes','source','extra-file','symlink'])
def test_invalid_sdk_is_refused_before_installation(tmp_path,change):
    for name in ('connector.json','lumen_connect.py','lumen_connect_gui.py'):
        shutil.copy2(ROOT/'desktop'/name,tmp_path/name)
    manifest=json.loads((tmp_path/'connector.json').read_text())
    if change=='bytes':(tmp_path/'lumen_connect.py').write_bytes(b'altered')
    elif change=='source':manifest['source']['revision']='unreviewed'
    elif change=='extra-file':manifest['files']['../outside.py']='0'*64
    else:
        (tmp_path/'lumen_connect.py').unlink();(tmp_path/'lumen_connect.py').symlink_to(ROOT/'desktop/lumen_connect.py')
    (tmp_path/'connector.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError):payload(tmp_path)
