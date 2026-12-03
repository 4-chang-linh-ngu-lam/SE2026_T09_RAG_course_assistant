"""Prepare or execute bounded MVP ingress and queue controls; never delete data."""

import argparse
import re
import subprocess

PROJECT = "pelagic-cat-492008-i2"
REGION = re.compile(r"^[a-z]+(?:-[a-z0-9]+)+[0-9]$")
QUEUE = re.compile(r"^lumi-mvp-[a-z0-9-]{1,60}$")


def commands(state: str, region: str, queues: list[str]) -> list[list[str]]:
    if state not in {"on", "off"} or not REGION.fullmatch(region):
        raise ValueError("Invalid MVP state or region")
    if not queues or len(set(queues)) != len(queues) or any(not QUEUE.fullmatch(q) for q in queues):
        raise ValueError("Provide unique MVP queue names")
    ingress = [
        "gcloud", "run", "services", "update", "lumi-mvp-gateway", "--project", PROJECT,
        "--region", region, "--ingress", "internal" if state == "off" else "all", "--quiet",
    ]
    queue_commands = [
        ["gcloud", "tasks", "queues", "pause" if state == "off" else "resume", q,
         "--project", PROJECT, "--location", region, "--quiet"]
        for q in queues
    ]
    return [ingress, *queue_commands] if state == "off" else [*queue_commands, ingress]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", choices=("on", "off"))
    parser.add_argument("--region", required=True)
    parser.add_argument("--queue", action="append", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    planned = commands(args.state, args.region, args.queue)
    if args.apply and not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    for command in planned:
        if args.apply:
            subprocess.run(command, check=True, timeout=120)
        else:
            print(subprocess.list2cmdline(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
