"""Validate secret-free YAML environment files used by Cloud Run plans."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_SECRET_KEY = re.compile(
    r"(?:SECRET|PASSWORD|DATABASE_URL|PRIVATE_KEY|API_KEY)(?!_FILE)|TOKEN(?!S(?:_|$)|IZER)",
    re.IGNORECASE,
)


def read_cloudrun_config(path: Path, *, require_iam: bool = True) -> dict[str, str | int | float | bool]:
    if not Path(path).is_file():
        raise ValueError("An existing configuration-only environment file is required")
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Cloud Run configuration must be a nonempty flat mapping")
    if any(not isinstance(name, str) or not isinstance(value, (str, int, float, bool)) for name, value in raw.items()):
        raise TypeError("Cloud Run environment values must be scalar")
    if any(_SECRET_KEY.search(name) for name in raw):
        raise ValueError("Cloud Run environment files cannot contain secret payload variables")
    for value in raw.values():
        if isinstance(value, str) and (
            "sk-or-v1-" in value or "BEGIN PRIVATE KEY" in value or "postgresql://" in value
            or "postgresql+psycopg://" in value and "@" in value and "://" in value
        ):
            raise ValueError("Cloud Run environment file contains a secret-like value")
    if require_iam and raw.get("CLOUD_RUN_IAM_AUTH_ENABLED") != "true":
        raise ValueError("Cloud Run profiles require application-level Cloud Run IAM transport")
    return raw
