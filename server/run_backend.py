"""Start the FastAPI dev server using the local virtualenv when present."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV_CANDIDATES = (
    ROOT / "server" / ".venv" / "Scripts" / "python.exe",
    ROOT / "server" / ".venv" / "bin" / "python",
    ROOT / ".venv" / "Scripts" / "python.exe",
    ROOT / ".venv" / "bin" / "python",
)


def pick_python() -> str:
    if os.environ.get("VIRTUAL_ENV"):
        return sys.executable
    for candidate in VENV_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def main() -> int:
    cmd = [
        pick_python(),
        "-m",
        "uvicorn",
        "--app-dir",
        "server",
        "--env-file",
        "server/.env",
        "api.main:app",
        "--reload",
    ]
    proc = subprocess.Popen(cmd, cwd=ROOT)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
