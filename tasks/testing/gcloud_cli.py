"""Invoke the Google Cloud CLI from both POSIX shells and Windows Python."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path


def _windows_command(
    args: Sequence[str], *, executable: str, powershell: str
) -> list[str]:
    if not args or args[0] != "gcloud":
        raise ValueError("Only gcloud commands are supported")
    powershell_script = str(Path(executable).with_suffix(".ps1"))
    return [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        powershell_script,
        *args[1:],
    ]


def run_gcloud(args: Sequence[str], **kwargs) -> subprocess.CompletedProcess:
    """Run a gcloud argv list without exposing values or requiring shell execution."""
    command = list(args)
    if not command or command[0] != "gcloud":
        raise ValueError("Only gcloud commands are supported")
    if os.name == "nt":
        executable = shutil.which("gcloud")
        if executable is None:
            raise FileNotFoundError("Google Cloud CLI is unavailable")
        if Path(executable).suffix.lower() in {".cmd", ".bat"}:
            command = _windows_command(
                command,
                executable=executable,
                powershell=shutil.which("powershell.exe") or "powershell.exe",
            )
        else:
            command[0] = executable
    check = kwargs.pop("check", False)
    return subprocess.run(command, check=check, **kwargs)
