"""Single-purpose offline recognizer child. No network, no other users' files."""

import os
import ctypes
import signal
from pathlib import Path
import resource
import sys
from .sandbox import restrict

if __name__ == "__main__":
    root, binary, model, language, parent = sys.argv[1:]
    try:
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
            sys.exit(126)
        restrict(root, binary, 0, read_only=(model,), network=False)
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 * 1024**2, 4 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (1800, 1800))
        os.chdir(root)
        os.execve(
            binary,
            [
                binary,
                "-m",
                model,
                "-f",
                str(Path(root) / "audio.wav"),
                "-l",
                language,
                "-t",
                "4",
                "-ng",
                "-oj",
                "-of",
                str(Path(root) / "transcript"),
            ],
            {"HOME": root, "LANG": "C.UTF-8", "OMP_NUM_THREADS": "4"},
        )
    except Exception:
        sys.exit(126)
