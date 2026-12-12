"""Exercise the configured Testing clamd with a clean file and EICAR test bytes."""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / ".testing"
ENV_FILE = TESTING_DIR / "testing.env"


def _testing_environment() -> dict[str, str]:
    if not ENV_FILE.is_file():
        raise RuntimeError("Testing environment is not provisioned")
    values: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    if values.get("LUMI_ENVIRONMENT") != "testing":
        raise RuntimeError("Malware smoke is restricted to the isolated Testing environment")
    return values


def run() -> dict[str, object]:
    _testing_environment()
    daemon = subprocess.run(
        ["docker", "info"], cwd=ROOT, capture_output=True, timeout=15, check=False
    )
    if daemon.returncode:
        raise RuntimeError("Testing Docker daemon is unavailable")
    command = [
        "docker",
        "compose",
        "--project-name",
        "lumi-testing",
        "--env-file",
        str(ENV_FILE),
        "-f",
        str(ROOT / "compose.yaml"),
        "-f",
        str(ROOT / "compose.testing.yaml"),
        "exec",
        "-T",
        "document",
        "python",
        "-m",
        "document_service.clamav_smoke",
    ]
    result = subprocess.run(
        command, cwd=ROOT, capture_output=True, timeout=240, check=False
    )
    if result.returncode:
        raise RuntimeError("ClamAV clean/EICAR Testing smoke did not pass")
    try:
        evidence = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("ClamAV smoke did not return structured evidence") from None
    if not isinstance(evidence, dict) or evidence.get("status") != "PASS":
        raise RuntimeError("ClamAV smoke evidence is invalid")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=TESTING_DIR / "artifacts" / f"clamav-smoke-{time.time_ns()}.json",
    )
    args = parser.parse_args()
    try:
        if not args.output.resolve().is_relative_to(TESTING_DIR.resolve()):
            raise RuntimeError("ClamAV evidence must remain inside the ignored Testing directory")
        result = run()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "candidate_sha": subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        cwd=ROOT,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=True,
                    ).stdout.strip(),
                    "completed_at_epoch": int(time.time()),
                    "result": result,
                },
                stream,
                sort_keys=True,
                indent=2,
            )
            stream.write("\n")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 2
    print(json.dumps({"status": "PASS", "evidence_path": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
