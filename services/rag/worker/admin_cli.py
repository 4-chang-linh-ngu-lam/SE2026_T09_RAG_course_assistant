"""Guarded operational commands that are not exposed as public endpoints."""

from __future__ import annotations

import argparse
import json

from sqlalchemy import create_engine

from .job_repository import JobRepository
from .secret_loader import runtime_secret


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("fence",))
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--attempt-token", required=True)
    parser.add_argument("--reason-code", required=True)
    parser.add_argument("--fail", action="store_true")
    args = parser.parse_args()
    engine = create_engine(runtime_secret("DOCUMENT_DATABASE_URL"))
    try:
        result = JobRepository(engine).fence(
            args.job_id,
            args.attempt_token,
            reason_code=args.reason_code,
            requeue=not args.fail,
        )
        print(json.dumps(result, default=str))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
