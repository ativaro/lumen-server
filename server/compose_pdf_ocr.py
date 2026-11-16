"""Tesseract for the PDF workshop's text layer: bound to its starter, then replaced by the program.

usage: compose_pdf_ocr.py <folder with ocr.png> <starter's process id>; prints Tesseract's word table."""

import ctypes
import os
from pathlib import Path
import signal
import sys

if __name__ == "__main__":
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(sys.argv[2]):
        raise SystemExit(126)
    try:
        os.execve(
            "/usr/bin/tesseract",
            ["/usr/bin/tesseract", str(Path(sys.argv[1]) / "ocr.png"), "stdout", "-l", "deu+eng", "--psm", "3", "tsv"],
            {"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "2"},
        )
    except OSError:
        raise SystemExit(126)
