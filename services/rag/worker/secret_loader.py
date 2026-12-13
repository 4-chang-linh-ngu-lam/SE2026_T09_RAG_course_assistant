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


def require_non_default_secret(
    name: str,
    *,
    allow_local_default: bool = False,
    default: str | None = None,
) -> str:
    """Resolve a required secret, failing closed on missing or placeholder values."""
    value = runtime_secret(name, default if allow_local_default else None)
    if not value:
        raise ValueError(f"missing required secret: {name}")
    if not allow_local_default and "change-me" in value.lower():
        raise ValueError(f"default placeholder secret forbidden outside local_dev: {name}")
    return value
