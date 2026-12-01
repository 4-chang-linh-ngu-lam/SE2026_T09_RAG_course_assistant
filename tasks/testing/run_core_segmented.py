"""Run Core pytest modules in collected order, with a fresh process per module."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "services/core"
ARTIFACTS = ROOT / ".testing/core-segments"
MAX_RSS_BYTES_DEFAULT = 12 * 1024**3


def _emit(record: dict[str, object]) -> None:
    print(json.dumps(record, sort_keys=True), flush=True)


def _collected_modules(timeout: int) -> list[str]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests",
            "--collect-only",
            "-q",
            "-W",
            "error",
            "-p",
            "no:cacheprovider",
        ],
        cwd=CORE,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Core test collection failed; no test execution was started")
    modules = []
    seen = set()
    for raw in result.stdout.decode("utf-8", errors="replace").splitlines():
        node_id = raw.strip()
        if "::" not in node_id:
            continue
        module = node_id.split("::", 1)[0]
        if module not in seen:
            modules.append(module)
            seen.add(module)
    if not modules:
        raise RuntimeError("Core test collection returned no test modules")
    return modules


def _peak_rss(pid: int) -> int:
    status = Path(f"/proc/{pid}/status")
    try:
        for line in status.read_text(encoding="ascii").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return 0


def _test_counts(output: str) -> dict[str, int]:
    counts = {name: 0 for name in ("passed", "failed", "errors", "skipped", "xfailed", "xpassed")}
    for name, value in re.findall(r"(\d+) (passed|failed|error|errors|skipped|xfailed|xpassed)", output):
        normalized = "errors" if value in {"error", "errors"} else value
        counts[normalized] += int(name)
    return counts


def _run_module(
    index: int,
    module: str,
    *,
    timeout: int,
    max_rss_bytes: int,
) -> dict[str, object]:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    junit_path = ARTIFACTS / f"{index:03d}.xml"
    command = [
        sys.executable,
        "-m",
        "pytest",
        module,
        "-q",
        "-W",
        "error",
        "-p",
        "no:cacheprovider",
        "--junitxml",
        str(junit_path),
    ]
    started = time.monotonic()
    peak_rss = 0
    stop_reason = None
    with tempfile.TemporaryFile() as output_file:
        process = subprocess.Popen(command, cwd=CORE, stdout=output_file, stderr=subprocess.STDOUT)
        while process.poll() is None:
            peak_rss = max(peak_rss, _peak_rss(process.pid))
            if peak_rss > max_rss_bytes:
                stop_reason = "rss_limit"
                process.kill()
                break
            if time.monotonic() - started > timeout:
                stop_reason = "timeout"
                process.kill()
                break
            time.sleep(0.2)
        process.wait(timeout=10)
        peak_rss = max(peak_rss, _peak_rss(process.pid))
        output_file.seek(0)
        output = output_file.read().decode("utf-8", errors="replace")

    counts = _test_counts(output)
    status = "PASS" if process.returncode == 0 and stop_reason is None else "FAIL"
    return {
        "kind": "core_test_segment",
        "module": module,
        "status": status,
        "exit_code": process.returncode,
        "reason": stop_reason,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "peak_rss_mib": round(peak_rss / 1024**2, 1),
        "junit": str(junit_path),
        **counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect-timeout", type=int, default=180)
    parser.add_argument("--segment-timeout", type=int, default=300)
    parser.add_argument("--max-rss-gib", type=float, default=12.0)
    args = parser.parse_args()
    if platform.system() != "Linux":
        _emit({"kind": "core_test_segments", "status": "BLOCKED", "reason": "requires Linux PostgreSQL Testing host"})
        return 2
    if not os.environ.get("TEST_DATABASE_URL"):
        _emit({"kind": "core_test_segments", "status": "BLOCKED", "reason": "TEST_DATABASE_URL is required"})
        return 2
    if args.collect_timeout <= 0 or args.segment_timeout <= 0 or args.max_rss_gib <= 0:
        parser.error("timeouts and RSS limit must be positive")
    try:
        modules = _collected_modules(args.collect_timeout)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        _emit({"kind": "core_test_segments", "status": "BLOCKED", "reason": "collection failed or timed out"})
        return 2

    _emit({"kind": "core_test_collection", "status": "PASS", "modules": len(modules), "order": "pytest-collected"})
    for index, module in enumerate(modules, 1):
        result = _run_module(
            index,
            module,
            timeout=args.segment_timeout,
            max_rss_bytes=int(args.max_rss_gib * 1024**3),
        )
        _emit(result)
        if result["status"] != "PASS":
            _emit({"kind": "core_test_segments", "status": "PARTIAL", "completed_modules": index - 1, "total_modules": len(modules), "evidence": "segmented_only"})
            return 1

    _emit({"kind": "core_test_segments", "status": "PASS", "completed_modules": len(modules), "evidence": "segmented_only_not_single_process_full_suite"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
