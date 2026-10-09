"""Offline decoder child, restricted to one job directory and fixed binary."""

import ctypes
import os
import resource
import signal
import sys
from .sandbox import restrict


if __name__ == "__main__":
    root, binary, parent, mode = sys.argv[1:]
    try:
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
            sys.exit(126)
        restrict(root, binary, 0, network=False)
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
        limit = (64 if mode in ("edit", "ocr") else 8) * 1024**2
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        os.chdir(root)
        os.execve(
            binary,
            [binary, os.path.join(root, "variant.png" if mode == "enhanced" else "original"), root],
            {"HOME": root, "LANG": "C.UTF-8", "GOMAXPROCS": "2", "GOMEMLIMIT": "512MiB"},
        )
    except Exception:
        sys.exit(126)
