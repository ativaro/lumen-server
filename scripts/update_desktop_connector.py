#!/usr/bin/env python3
"""Generate the Server SDK from one committed Desktop revision, or check the pinned artifact."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import subprocess

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('desktop',nargs='?',type=Path,help='Reviewed Desktop Git checkout; omit to verify the current pin')
    args=parser.parse_args()
    if args.desktop:
        source=args.desktop.resolve(strict=True)
        revision=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
        blobs={}
        for name in ('lumen_connect.py','lumen_connect_gui.py'):
            data=subprocess.check_output(['git','-C',str(source),'show',revision+':files/'+name])
            if data!=(source/'files'/name).read_bytes():
                raise ValueError('Commit Desktop connector changes before updating the SDK')
            blobs[name]=data
        manifest={'version':1,'source':{'repository':'lumen-desktop','revision':revision},
                  'files':{name:hashlib.sha256(data).hexdigest() for name,data in blobs.items()}}
        for name,data in blobs.items(): (ROOT/'desktop'/name).write_bytes(data)
        (ROOT/'desktop/connector.json').write_text(json.dumps(manifest,indent=2)+'\n')
    runpy.run_path(str(ROOT/'desktop/install.py'))['connector_payload']()
    print('Pinned Desktop connector verified')


if __name__=='__main__':main()
