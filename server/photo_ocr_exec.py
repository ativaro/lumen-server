"""Offline Tesseract child with bounded CPU/memory and parent-death cleanup."""

import ctypes
import os
import resource
import signal
import sys
from .sandbox import restrict

if __name__ == "__main__":
    root, binary, parent = sys.argv[1:]
    try:
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
            sys.exit(126)
        restrict(root, binary, 0, network=False)
        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024**2, 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
        os.chdir(root)
        os.execve(
            binary,
            [binary, os.path.join(root, "ocr.png"), "stdout", "-l", "deu+eng", "--psm", "3"],
            {"HOME": root, "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "2"},
        )
    except Exception:
        sys.exit(126)
