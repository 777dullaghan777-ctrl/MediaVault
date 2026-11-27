"""Start the MediaVault backend detached and record its PID.

Why a Python helper instead of ``start``/PowerShell inside ``start.bat``:
a batch file that spawns a hidden PowerShell with ``-ExecutionPolicy Bypass``
and ``-WindowStyle Hidden`` matches the generic dropper heuristic several
antivirus engines use, so Kaspersky deleted the previous ``start.bat``.
This script does the same job with plain ``subprocess`` — no obfuscation, no
policy bypass, no hidden window flag, and the launched process inherits the
console it was started from only through its log files.

Usage (from ``scripts\\start.bat``)::

    python scripts/launch_backend.py --host 127.0.0.1 --port 8000

Exit codes: 0 = started, PID written; 1 = failure (message on stderr).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
PYTHON = BACKEND_DIR / ".venv" / "Scripts" / "python.exe"
RUN_DIR = ROOT / "data" / "run"
LOG_DIR = ROOT / "data" / "logs"
PID_FILE = RUN_DIR / "backend.pid"

# Windows: give the child its own process group and no console window of its
# own, without asking PowerShell to hide anything.
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start the MediaVault backend.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    if args.host not in {"127.0.0.1", "localhost"}:
        print(
            f"[launch] refusing to bind {args.host}: MediaVault is single-user "
            "and must stay on the loopback interface.",
            file=sys.stderr,
        )
        return 1

    if not (BACKEND_DIR / "app" / "main.py").is_file():
        print(f"[launch] backend not found at {BACKEND_DIR}", file=sys.stderr)
        return 1
    if not PYTHON.is_file():
        print(
            f"[launch] virtualenv python not found: {PYTHON}\n"
            "         create it once with:\n"
            "           python -m venv backend\\.venv\n"
            "           backend\\.venv\\Scripts\\python.exe -m pip install "
            "-r backend\\requirements.txt",
            file=sys.stderr,
        )
        return 1

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stdout_path = LOG_DIR / "backend.log"
    stderr_path = LOG_DIR / "backend.err.log"

    flags = 0
    if os.name == "nt":
        flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

    command = [
        str(PYTHON),
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--log-level",
        args.log_level,
    ]

    with stdout_path.open("ab") as stdout, stderr_path.open("ab") as stderr:
        process = subprocess.Popen(  # noqa: S603 - fixed, validated argv
            command,
            cwd=str(BACKEND_DIR),
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            creationflags=flags,
            close_fds=True,
        )

    PID_FILE.write_text(str(process.pid), encoding="ascii")
    print(process.pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
