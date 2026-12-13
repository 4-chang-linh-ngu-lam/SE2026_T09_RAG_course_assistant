"""Read runtime secrets from mounted files without logging their values."""

from __future__ import annotations

import os
from pathlib import Path


def runtime_secret(name: str, default: str | None = None) -> str | None:
    file_name = os.environ.get(f"{name}_FILE")
    if file_name:
        value = Path(file_name).read_text("utf-8").strip()
    else:
        value = os.environ.get(name, default)
    value = value.strip() if isinstance(value, str) else value
    return value or default
