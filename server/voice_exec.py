"""Single offline synthesis chunk; native engine never receives network access."""

import ctypes
import os
from pathlib import Path
import resource
import signal
import sys
from .sandbox import restrict

if __name__ == "__main__":
    root, binary, model, projector, language, parent = sys.argv[1:]
    try:
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
            sys.exit(126)
        restrict(root, binary, 0, read_only=(model, projector), network=False)
        resource.setrlimit(resource.RLIMIT_AS, (7 * 1024**3, 7 * 1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE, (4 * 1024**2, 4 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (300, 300))
        os.chdir(root)
        os.execve(
            binary,
            [
                binary,
                "-m",
                model,
                "-mm",
                projector,
                "-f",
                str(Path(root) / "text.txt"),
                "--tts-lang",
                language,
                "-t",
                "4",
                "-c",
                "2048",
                "-n",
                "256",
                "-ngl",
                "0",
                "--no-mmproj-offload",
                "--seed",
                "123",
                "-o",
                str(Path(root) / "audio.wav"),
            ],
            {"HOME": root, "LANG": "C.UTF-8", "OMP_NUM_THREADS": "4"},
        )
    except Exception:
        sys.exit(126)
