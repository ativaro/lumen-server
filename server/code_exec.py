"""Trusted Git operations still run inside the same project boundary."""
import os
import sys
from pathlib import Path
from sandbox import restrict

if __name__ == '__main__':
    root, *command = sys.argv[1:]
    root = Path(root)
    restrict(root / 'tmp', '/usr/bin/git', 0, project_metadata=True,
             project_paths=(root / 'saved', root / 'working', root / 'shell-home'))
    os.execv('/usr/bin/git', ['/usr/bin/git', *command])
