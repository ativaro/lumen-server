"""Bounded PDF text extraction in a short-lived process without service credentials."""
import subprocess
import sys
import tempfile
from fastapi import HTTPException

PROGRAM=r'''
import io,resource,sys
resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(5,5))
resource.setrlimit(resource.RLIMIT_FSIZE,(250000,250000))
from pypdf import PdfReader
reader=PdfReader(io.BytesIO(sys.stdin.buffer.read(10*1024**2+1)),strict=True)
if reader.is_encrypted or len(reader.pages)>100:raise ValueError('PDF limit')
parts=[];size=0
for page in reader.pages:
 text=page.extract_text() or '';size+=len(text)
 if size>60000:raise ValueError('text limit')
 parts.append(text)
text='\n'.join(parts)
if not text.strip():raise ValueError('No text layer')
sys.stdout.write(text)
'''


def extract(data):
    try:
        with tempfile.TemporaryFile() as output:
            result=subprocess.run([sys.executable,'-I','-c',PROGRAM],input=data,stdout=output,stderr=subprocess.DEVNULL,timeout=8,env={'LANG':'C.UTF-8'})
            output.seek(0);raw=output.read(240001)
        if result.returncode or len(raw)>240000:raise ValueError('PDF rejected')
        text=raw.decode('utf-8')
        if len(text)>60000:raise ValueError('PDF limit')
        return text
    except (OSError,ValueError,subprocess.TimeoutExpired):raise HTTPException(422,'PDF nicht lesbar. Benötigt eine Textebene, höchstens 10 MB, 100 Seiten und 60.000 Zeichen; keine verschlüsselte Datei.') from None
