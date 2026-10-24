"""Bounded PDF text extraction in a short-lived process without service credentials."""
import subprocess
import sys
import tempfile
from pathlib import Path
from fastapi import HTTPException
from .document_errors import MESSAGES, failure_message

PROGRAM=r'''
import io,json,resource,sys
resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
resource.setrlimit(resource.RLIMIT_CPU,(5,5))
resource.setrlimit(resource.RLIMIT_FSIZE,(250000,250000))
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
sys.path.insert(0,sys.argv[2])
from document_errors import DocumentReadError,error_code
try:
 from pypdf import PdfReader
 from pypdf.errors import FileNotDecryptedError,LimitReachedError,WrongPasswordError
 data=sys.stdin.buffer.read(10*1024**2+1)
 if len(data)>10*1024**2:raise DocumentReadError('limit')
 try:
  reader=PdfReader(io.BytesIO(data),strict=False)
  if reader.is_encrypted:raise DocumentReadError('encrypted')
  if len(reader.pages)>100:raise DocumentReadError('limit')
  parts=[];size=0;has_text=False
  for index,page in enumerate(reader.pages,1):
   text=page.extract_text() or '';size+=len(text)
   has_text=has_text or bool(text.strip())
   if size>60000:raise DocumentReadError('limit')
   parts.append(('Page '+str(index)+'\n' if sys.argv[1]=='cited' else '')+text)
 except (FileNotDecryptedError,WrongPasswordError):raise DocumentReadError('encrypted') from None
 except LimitReachedError:raise DocumentReadError('budget') from None
 text='\n'.join(parts)
 if not has_text:raise DocumentReadError('no_text')
 sys.stdout.write(text)
except Exception as error:
 print(json.dumps({'error':error_code(error)}))
 raise SystemExit(2)
'''


def extract(data, citations=False):
    try:
        with tempfile.TemporaryFile() as output:
            result=subprocess.run([sys.executable,'-I','-c',PROGRAM,'cited' if citations else 'plain',str(Path(__file__).resolve().parent)],input=data,stdout=output,stderr=subprocess.DEVNULL,timeout=8,env={'LANG':'C.UTF-8'})
            output.seek(0);raw=output.read(240001)
        if len(raw)>240000:raise HTTPException(422,MESSAGES['budget'])
        if result.returncode:raise HTTPException(422,failure_message(raw,result.returncode))
        text=raw.decode('utf-8')
        if len(text)>60000:raise HTTPException(422,MESSAGES['limit'])
        return text
    except subprocess.TimeoutExpired:raise HTTPException(422,MESSAGES['budget']) from None
    except OSError:raise HTTPException(422,MESSAGES['unavailable']) from None
    except ValueError:raise HTTPException(422,MESSAGES['parser_error']) from None
