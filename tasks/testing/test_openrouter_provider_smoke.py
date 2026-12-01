import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_provider_smoke_fails_closed_without_autorecharge_confirmation():
    result = subprocess.run(
        [sys.executable, str(ROOT / "tasks/testing/openrouter_provider_smoke.py")],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 2
    assert json.loads(result.stdout) == {
        "status": "BLOCKED",
        "reason": "verify disabled auto-topup before paid inference",
    }
    assert result.stderr == b""
