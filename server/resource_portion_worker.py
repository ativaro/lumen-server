"""One credential-free, file-backed parser invocation; output is always bounded."""

import codecs
import json
import os
from pathlib import Path
import resource
import sys

resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
resource.setrlimit(resource.RLIMIT_FSIZE, (300000, 300000))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from document_errors import DocumentReadError, error_code


def parts(stream, format):
    if format == "text":
        decoder = codecs.getincrementaldecoder("utf-8")()
        while block := stream.read(65536):
            yield decoder.decode(block)
        yield decoder.decode(b"", final=True)
    elif format == "pdf":
        from pypdf import PdfReader
        from pypdf.errors import FileNotDecryptedError, LimitReachedError, WrongPasswordError

        try:
            reader = PdfReader(stream, strict=False)
            if reader.is_encrypted:
                raise DocumentReadError("encrypted")
            for index, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                if text.strip():
                    yield f"Page {index}\n{text}\n"
        except (FileNotDecryptedError, WrongPasswordError):
            raise DocumentReadError("encrypted") from None
        except LimitReachedError:
            raise DocumentReadError("budget") from None
    else:
        from office_text import iter_text

        yield from iter_text(stream, "." + format)


def portion(stream, format, offset):
    skipped, used, output = 0, 0, []
    for part in parts(stream, format):
        if "\0" in part:
            raise ValueError("Control character")
        if skipped + len(part) <= offset:
            skipped += len(part)
            continue
        part = part[max(0, offset - skipped) :]
        skipped = offset
        available = 60000 - used
        output.append(part[:available])
        used += min(available, len(part))
        if len(part) > available:
            return dict(text="".join(output), next_offset=offset + used)
    text = "".join(output)
    if format != "text" and offset == 0 and not text.strip():
        raise DocumentReadError("no_text")
    return dict(text=text, next_offset=None)


if __name__ == "__main__":
    try:
        with os.fdopen(int(sys.argv[1]), "rb", closefd=False) as stream:
            stream.seek(0)
            print(json.dumps(portion(stream, sys.argv[2], int(sys.argv[3])), ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"error": error_code(error)}))
        raise SystemExit(2)
