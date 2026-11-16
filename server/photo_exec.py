"""Native codec child of the Python decoders: it inherits their sandbox and gets its own budgets."""

import ctypes
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys


def run_codec(command, directory, timeout):
    # A fresh launcher binds each native child to its parent's lifetime, too.
    return subprocess.run([sys.executable, str(Path(__file__).resolve()), str(directory),
                           command[0], str(os.getpid()), "codec", *command[1:]],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=timeout).stdout


if __name__ == "__main__":
    root, binary, parent, mode, *arguments = sys.argv[1:]
    try:
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
            sys.exit(126)
        # Invoked inside photo_decode/photo_video_exec: inherit their Landlock,
        # seccomp and resource limits without reopening the source parent folder.
        if mode != "codec" or binary not in ("/usr/bin/convert", "/usr/bin/djxl", "/usr/bin/ffmpeg", "/usr/bin/ffprobe"):
            sys.exit(126)
        memory = 2 * 1024**3
        current = resource.getrlimit(resource.RLIMIT_AS)[1]
        if current != resource.RLIM_INFINITY:
            memory = min(memory, current)
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        limit = (512 if binary in ('/usr/bin/convert','/usr/bin/djxl') else 128) * 1024**2
        current = resource.getrlimit(resource.RLIMIT_FSIZE)[1]
        if current != resource.RLIM_INFINITY:
            limit = min(limit, current)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        cpu = 900
        current = resource.getrlimit(resource.RLIMIT_CPU)[1]
        if current != resource.RLIM_INFINITY:
            cpu = min(cpu, current)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        os.chdir(root)
        os.execve(
            binary,
            [binary, *arguments],
            {"HOME": root, "LANG": "C.UTF-8", "GOMAXPROCS": "2", "GOMEMLIMIT": "512MiB"},
        )
    except Exception:
        sys.exit(126)
