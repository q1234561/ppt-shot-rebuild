"""Run package Python scripts with predictable UTF-8 diagnostic output."""
from __future__ import annotations

import os
import subprocess
import sys

EXIT_LOG_DECODE = 125


def run(args, *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    command = [sys.executable, *map(str, args)]
    result = subprocess.run(command, capture_output=True, timeout=timeout, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    stdout = result.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    stderr = result.stderr.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return subprocess.CompletedProcess(command, result.returncode, stdout, stderr)
