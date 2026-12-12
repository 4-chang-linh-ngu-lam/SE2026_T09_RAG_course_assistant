"""Run the accepted synthetic 358-CCU journeys against an isolated Testing stack.

The runner requires an ignored fixture file with synthetic users and concrete
HTTP steps. It never invents service data, targets only a loopback Gateway, and
will not run the real-AI profile without a bounded request/token estimate and
explicit billing-safety confirmation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import httpx
    import psutil
except ImportError as exc:
    raise SystemExit(f"BLOCKED: install Testing dependencies first ({type(exc).__name__})") from None

ROOT = Path(__file__).resolve().parents[2]
MIX = {
    "classroom": 35,
    "document": 20,
    "practice_assignment": 25,
    "tutor": 15,
    "notification": 5,
}
INPUT_PRICE_USD_PER_MILLION = 2.50
OUTPUT_PRICE_USD_PER_MILLION = 15.00
REAL_AI_BUDGET_USD = 2.50


class LoadConfigError(ValueError):
    pass


def _login_payload(user: dict[str, Any]) -> dict[str, str]:
    email = user.get("email")
    username = user.get("username")
    if (email is None) == (username is None):
        raise LoadConfigError("each synthetic account must include exactly one email or username")
    identifier_name, identifier = ("email", email) if email is not None else ("username", username)
    password = user.get("password")
    if not isinstance(identifier, str) or not identifier.strip() or not isinstance(password, str) or not password:
        raise LoadConfigError("synthetic login identifier and password must be non-empty strings")
    return {identifier_name: identifier, "password": password}


@dataclass
class Metrics:
    started_at: float = field(default_factory=time.time)
    requests: int = 0
    statuses: Counter = field(default_factory=Counter)
    steady_statuses: Counter = field(default_factory=Counter)
    business_operations: int = 0
    operations_failed: int = 0
    steady_business_operations: int = 0
    steady_operations_failed: int = 0
    warmup_business_operations: int = 0
    warmup_operations_failed: int = 0
    cooldown_business_operations: int = 0
    cooldown_operations_failed: int = 0
    failed_requests: int = 0
    steady_failed_requests: int = 0
    timeouts: int = 0
    steady_timeouts: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    categories: Counter = field(default_factory=Counter)
    read_write_operations: Counter = field(default_factory=Counter)
    warmup_statuses: Counter = field(default_factory=Counter)
    cooldown_statuses: Counter = field(default_factory=Counter)
    latency_by_slo: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    resource_samples: list[dict[str, float]] = field(default_factory=list)
    abort_reason: str | None = None
    abort_5xx_rate: float = 0.01

    def record(self, category: str, status: int, latency_ms: float, expected: set[int], *, slo_class: str, operation: str = "auth", timed_out=False, warmup=False, cooldown=False):
        self.requests += 1
        self.statuses[str(status)] += 1
        self.categories[category] += 1
        if operation in {"read", "write"}:
            self.read_write_operations[operation] += 1
        if warmup:
            self.warmup_statuses[str(status)] += 1
        elif cooldown:
            self.cooldown_statuses[str(status)] += 1
        else:
            self.steady_statuses[str(status)] += 1
            self.latencies_ms.append(latency_ms)
            self.latency_by_slo[slo_class].append(latency_ms)
        failed = status not in expected or status >= 500 or status == 429
        if failed:
            self.failed_requests += 1
            if not warmup and not cooldown:
                self.steady_failed_requests += 1
        if timed_out:
            self.timeouts += 1
        if not warmup and not cooldown:
            if timed_out:
                self.steady_timeouts += 1
            sample_count = sum(self.steady_statuses.values())
            server_errors = sum(count for code, count in self.steady_statuses.items() if code.startswith("5"))
            if sample_count >= 100 and server_errors / sample_count > self.abort_5xx_rate:
                self.abort_reason = "steady-state HTTP 5xx rate exceeded abort threshold"

    def record_business_operation(self, *, failed: bool, warmup: bool, cooldown: bool) -> None:
        self.business_operations += 1
        if failed:
            self.operations_failed += 1
        if warmup:
            self.warmup_business_operations += 1
            if failed:
                self.warmup_operations_failed += 1
            return
        if cooldown:
            self.cooldown_business_operations += 1
            if failed:
                self.cooldown_operations_failed += 1
            return
        self.steady_business_operations += 1
        if failed:
            self.steady_operations_failed += 1


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil((p / 100) * len(ordered)) - 1)], 3)


def distribute_users(user_count: int) -> dict[str, int]:
    if type(user_count) is not int or not 1 <= user_count <= 358:
        raise LoadConfigError("virtual user count must be between 1 and the accepted 358 CCU target")
    floors = {name: user_count * weight // 100 for name, weight in MIX.items()}
    remainder = user_count - sum(floors.values())
    order = sorted(MIX, key=lambda name: (-(user_count * MIX[name] % 100), list(MIX).index(name)))
    for name in order[:remainder]:
        floors[name] += 1
    return floors


def estimate_real_ai_cost(config: dict[str, Any]) -> float:
    ai = config.get("real_ai")
    if not isinstance(ai, dict) or ai.get("billing_safety_confirmed") is not True:
        raise LoadConfigError("real-AI profile requires confirmed disabled auto-topup and available prepaid credits")
    if ai.get("model") != "openai/gpt-5.5" or ai.get("provider") != "openai/flex":
        raise LoadConfigError("real-AI profile must use the accepted GPT-5.5/OpenAI-Flex route")
    provider_rpm = ai.get("provider_rpm_limit")
    provider_tpm = ai.get("provider_tpm_limit")
    planned_rpm = ai.get("planned_requests_per_minute")
    ledger_rpm = ai.get("local_ledger_requests_per_minute")
    if any(type(value) is not int or value < 1 for value in (provider_rpm, provider_tpm, planned_rpm, ledger_rpm)):
        raise LoadConfigError("real-AI profile requires verified provider RPM/TPM and local-ledger RPM limits")
    if planned_rpm > provider_rpm or planned_rpm > ledger_rpm:
        raise LoadConfigError("planned real-AI RPM exceeds provider or durable-ledger RPM limits")
    max_requests = ai.get("max_inference_requests")
    max_input = ai.get("max_input_tokens_per_request")
    max_output = ai.get("max_output_tokens_per_request")
    if any(type(value) is not int or value < 0 for value in (max_requests, max_input, max_output)):
        raise LoadConfigError("real-AI profile requires integer request and token ceilings")
    if max_input > 16_384 or max_output > 768:
        raise LoadConfigError("real-AI token ceiling exceeds the Testing provider profile")
    if planned_rpm * (max_input + max_output) > provider_tpm:
        raise LoadConfigError("planned real-AI token rate exceeds the verified provider TPM limit")
    estimate = max_requests * (
        max_input * INPUT_PRICE_USD_PER_MILLION
        + max_output * OUTPUT_PRICE_USD_PER_MILLION
    ) / 1_000_000
    declared = ai.get("estimated_cost_usd")
    if not isinstance(declared, (int, float)) or not math.isfinite(declared) or declared < estimate:
        raise LoadConfigError("declared real-AI cost estimate is below the computed token ceiling")
    if declared > REAL_AI_BUDGET_USD:
        raise LoadConfigError("real-AI profile exceeds the accepted local API budget cap")
    if type(ai.get("provider_quota_verified")) is not bool or not ai["provider_quota_verified"]:
        raise LoadConfigError("real-AI profile requires a verified upstream provider quota")
    return round(estimate, 12)


def load_config(path: Path, *, profile: str, user_count: int) -> dict[str, Any]:
    if not path.resolve().is_relative_to((ROOT / ".testing").resolve()):
        raise LoadConfigError("load fixture must remain inside the ignored Testing directory")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise LoadConfigError("Testing fixture file is unavailable or invalid JSON") from None
    if not isinstance(config, dict):
        raise LoadConfigError("fixture root must be an object")
    base_url = config.get("base_url")
    parsed = urlsplit(base_url if isinstance(base_url, str) else "")
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise LoadConfigError("load target must be a loopback Testing Gateway; Production hosts are forbidden")
    web_origin = config.get("web_origin")
    parsed_web_origin = urlsplit(web_origin if isinstance(web_origin, str) else "")
    if (
        parsed_web_origin.scheme not in {"http", "https"}
        or parsed_web_origin.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed_web_origin.username
        or parsed_web_origin.password
        or parsed_web_origin.path not in {"", "/"}
        or parsed_web_origin.query
        or parsed_web_origin.fragment
    ):
        raise LoadConfigError("fixture must declare a loopback Testing WEB_ORIGIN for CSRF-protected session operations")
    if config.get("mix") not in (None, MIX):
        raise LoadConfigError("workload mix is fixed by TL-AC-01 and cannot be overridden")
    if config.get("workflows") is None or set(config["workflows"]) != set(MIX):
        raise LoadConfigError("fixture must define all five accepted user journeys")
    users = config.get("users")
    if not isinstance(users, list) or len(users) < user_count:
        raise LoadConfigError("fixture must contain one synthetic account per virtual user")
    if any(not isinstance(user, dict) for user in users[:user_count]):
        raise LoadConfigError("each synthetic account fixture must be an object")
    login_payloads = [_login_payload(user) for user in users[:user_count]]
    identifiers = [next(value for key, value in payload.items() if key != "password") for payload in login_payloads]
    if len({identifier.casefold() for identifier in identifiers}) != user_count:
        raise LoadConfigError("each virtual user must have a distinct synthetic account")
    def validate_steps(category: str, steps: Any, *, required: bool) -> None:
        if not isinstance(steps, list) or (required and not steps):
            raise LoadConfigError(f"workflow {category} must contain executable HTTP steps")
        seen_step_ids = set()
        for step in steps:
            if not isinstance(step, dict) or step.get("method") not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                raise LoadConfigError(f"workflow {category} contains an invalid HTTP step")
            if step.get("operation") not in {"read", "write"}:
                raise LoadConfigError(f"workflow {category} steps must declare read/write distribution")
            if not isinstance(step.get("path"), str) or not step["path"].startswith("/api/v1/"):
                raise LoadConfigError(f"workflow {category} paths must use the Gateway public API")
            if step.get("slo_class") not in {"auth", "crud", "analytics", "ai", "other"}:
                raise LoadConfigError(f"workflow {category} steps must declare an SLO class")
            step_timeout = step.get("timeout_seconds", config.get("timeout_seconds", 15))
            if (
                isinstance(step_timeout, bool)
                or not isinstance(step_timeout, (int, float))
                or not math.isfinite(step_timeout)
                or not 0.1 <= step_timeout <= 180
            ):
                raise LoadConfigError(f"workflow {category} request timeout must be finite and bounded")
            if step.get("slo_class") == "ai" and step_timeout > 60:
                raise LoadConfigError("AI request timeout cannot exceed the accepted 60 seconds")
            expected = step.get("expected_status", [200])
            if not isinstance(expected, list) or not expected or any(type(code) is not int for code in expected):
                raise LoadConfigError(f"workflow {category} must declare expected HTTP statuses")
            once = step.get("once_per_vu", False)
            if type(once) is not bool:
                raise LoadConfigError(f"workflow {category} once_per_vu must be a boolean")
            if once:
                step_id = step.get("step_id")
                if not isinstance(step_id, str) or not step_id or step_id in seen_step_ids:
                    raise LoadConfigError(f"workflow {category} one-time steps need unique step_id values")
                seen_step_ids.add(step_id)

    for category, steps in config["workflows"].items():
        validate_steps(category, steps, required=True)
    teardown = config.get("teardown", {})
    if not isinstance(teardown, dict) or set(teardown) - set(MIX):
        raise LoadConfigError("fixture teardown must map only accepted workload categories")
    for category, steps in teardown.items():
        validate_steps(category, steps, required=False)
    profile = profile.lower()
    if profile not in {"system-capacity", "real-ai"}:
        raise LoadConfigError("profile must be system-capacity or real-ai")
    if profile == "real-ai" and user_count != 1:
        raise LoadConfigError("real-AI profile is bounded to a single inference request")
    real_user_variables = users[0].get("variables") or {} if profile == "real-ai" else {}
    if profile == "real-ai" and (
        users[0].get("role") != "STUDENT"
        or not isinstance(real_user_variables, dict)
        or not isinstance(real_user_variables.get("conversation_id"), str)
    ):
        raise LoadConfigError("real-AI profile requires one authorized synthetic Tutor student")
    dependency = config.get("ai_dependency_mode")
    if profile == "system-capacity" and dependency != "controlled":
        raise LoadConfigError("system-capacity profile requires an explicit controlled AI dependency")
    if profile == "real-ai" and dependency != "openrouter":
        raise LoadConfigError("real-AI profile must use the accepted OpenRouter route")
    tutor_steps = config["workflows"].get("tutor", [])
    if not any(
        step.get("method") == "POST"
        and step.get("slo_class") == "ai"
        and "/tutor/conversations/" in step.get("path", "")
        and step.get("path", "").endswith("/messages")
        for step in tutor_steps
    ):
        raise LoadConfigError("Tutor journey must execute an actual public BFF inference request")
    if profile == "real-ai":
        estimate_real_ai_cost(config)
        readiness = config.get("real_ai_source_readiness")
        active_version = readiness.get("active_document_version_id") if isinstance(readiness, dict) else None
        if (
            not isinstance(readiness, dict)
            or readiness.get("ready") is not True
            or readiness.get("source_authorized") is not True
            or not isinstance(active_version, str)
            or str((users[0].get("variables") or {}).get("document_version_id")) != active_version
        ):
            raise LoadConfigError("real-AI inference requires the exact authorized active synthetic version")
    elif config.get("controlled_ai_ready") is not True:
        raise LoadConfigError("controlled AI runtime health confirmation is required for system-capacity tests")
    else:
        readiness = config.get("controlled_ai_readiness")
        active_version = readiness.get("active_document_version_id") if isinstance(readiness, dict) else None
        cited_sources = readiness.get("citation_source_ids") if isinstance(readiness, dict) else None
        if (
            not isinstance(readiness, dict)
            or readiness.get("ready") is not True
            or readiness.get("provider") != "testing-controlled-grounded-generator-v1"
            or readiness.get("source_revalidation_verified") is not True
            or not isinstance(active_version, str)
            or not isinstance(cited_sources, list)
            or active_version not in cited_sources
        ):
            raise LoadConfigError(
                "system-capacity requires a successful authorized Tutor citation for the active synthetic version"
            )
        fixture_versions = {
            str((user.get("variables") or {}).get("document_version_id"))
            for user in users[:user_count]
            if isinstance(user.get("variables") or {}, dict)
        }
        if active_version not in fixture_versions:
            raise LoadConfigError(
                "controlled readiness citation does not match the load fixture's immutable source version"
            )
    config["fixture_dir"] = str(path.resolve().parent)
    return config


def _format_value(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return value.format_map(defaultdict(str, context))
    if isinstance(value, list):
        return [_format_value(item, context) for item in value]
    if isinstance(value, dict):
        return {key: _format_value(item, context) for key, item in value.items()}
    return value


async def _request_step(client: httpx.AsyncClient, token: str, step: dict, context: dict[str, Any], category: str, metrics: Metrics, *, warmup: bool, cooldown: bool = False) -> bool:
    method = step["method"]
    url = context["base_url"] + _format_value(step["path"], context)
    headers = {str(k): str(_format_value(v, context)) for k, v in (step.get("headers") or {}).items()}
    headers.setdefault("Authorization", f"Bearer {token}")
    body = _format_value(step.get("body"), context)
    started = time.perf_counter()
    success = False
    try:
        timeout = float(step.get("timeout_seconds", context["timeout_seconds"]))
        if step["slo_class"] == "ai" and timeout > 60:
            raise LoadConfigError("AI request timeout cannot exceed the accepted 60 seconds")
        file_path = step.get("file_path")
        if file_path:
            path = (Path(context["fixture_dir"]) / str(file_path)).resolve()
            if not path.is_relative_to(Path(context["fixture_dir"]).resolve()) or not path.is_file():
                raise LoadConfigError("upload fixture must be a file inside the ignored Testing fixture directory")
            form = _format_value(step.get("form") or {}, context)
            with path.open("rb") as stream:
                response = await client.request(
                    method,
                    url,
                    headers=headers,
                    data=form,
                    files={str(step.get("file_field", "file")): (path.name, stream, str(step.get("content_type", "application/octet-stream")))},
                    timeout=timeout,
                )
        else:
            response = await client.request(method, url, headers=headers, json=body, timeout=timeout)
        elapsed = (time.perf_counter() - started) * 1000
        expected = set(step.get("expected_status", [200]))
        metrics.record(category, response.status_code, elapsed, expected, slo_class=step["slo_class"], operation=step["operation"], warmup=warmup, cooldown=cooldown)
        if response.status_code not in expected:
            context["last_step_failed"] = True
        else:
            success = True
        capture = step.get("capture") or {}
        if response.status_code in expected and capture:
            try:
                payload = response.json()
                for name, key_path in capture.items():
                    current = payload
                    for part in str(key_path).split("."):
                        current = current[part]
                    context[name] = current
            except (ValueError, KeyError, TypeError):
                context["last_step_failed"] = True
                success = False
    except httpx.TimeoutException:
        metrics.record(category, 0, (time.perf_counter() - started) * 1000, set(), slo_class=step["slo_class"], operation=step["operation"], timed_out=True, warmup=warmup, cooldown=cooldown)
        context["last_step_failed"] = True
        success = False
    except httpx.HTTPError:
        metrics.record(category, 0, (time.perf_counter() - started) * 1000, set(), slo_class=step["slo_class"], operation=step["operation"], warmup=warmup, cooldown=cooldown)
        context["last_step_failed"] = True
        success = False
    return success


async def _logout_user(client: httpx.AsyncClient, context: dict[str, Any], metrics: Metrics, *, timeout: float, warmup: bool, cooldown: bool) -> None:
    if not client.cookies:
        return
    started = time.perf_counter()
    timed_out = False
    try:
        response = await client.post(
            context["base_url"] + "/api/v1/auth/logout",
            headers={"Origin": context["web_origin"]},
            timeout=timeout,
        )
        status = response.status_code
    except httpx.TimeoutException:
        status, timed_out = 0, True
    except httpx.HTTPError:
        status = 0
    metrics.record(
        "auth",
        status,
        (time.perf_counter() - started) * 1000,
        {204},
        slo_class="auth",
        timed_out=timed_out,
        warmup=warmup,
        cooldown=cooldown,
    )
    metrics.record_business_operation(failed=status != 204, warmup=warmup, cooldown=cooldown)


def _sample_resources(config: dict[str, Any]) -> dict[str, float]:
    cpu = psutil.cpu_percent(interval=None)
    memory = psutil.virtual_memory().percent
    disk = psutil.disk_usage(str(ROOT)).percent
    sample = {"cpu_percent": round(cpu, 2), "memory_percent": round(memory, 2), "disk_used_percent": round(disk, 2)}
    abort = config.get("abort_thresholds") or {}
    if cpu >= float(abort.get("cpu_percent", 98)):
        sample["abort"] = 1.0
    if memory >= float(abort.get("memory_percent", 95)):
        sample["abort"] = 1.0
    if disk >= float(abort.get("disk_used_percent", 95)):
        sample["abort"] = 1.0
    return sample


def summarize(metrics: Metrics, *, profile: str, users: int, estimate: float | None) -> dict[str, Any]:
    total = sum(metrics.statuses.values())
    five_xx = sum(count for status, count in metrics.statuses.items() if status.startswith("5"))
    four_xx = sum(count for status, count in metrics.steady_statuses.items() if status.isdigit() and 400 <= int(status) < 500)
    four_twenty_nines = metrics.steady_statuses.get("429", 0)
    steady_total = sum(metrics.steady_statuses.values())
    steady_5xx = sum(count for status, count in metrics.steady_statuses.items() if status.startswith("5"))
    latency_by_slo = {
        name: {
            "p50": percentile(values, 50),
            "p95": percentile(values, 95),
            "p99": percentile(values, 99),
        }
        for name, values in metrics.latency_by_slo.items()
    }
    latency_by_slo["accepted_thresholds"] = {
        "auth_p95_ms": 200,
        "crud_p95_ms": 500,
        "analytics_p95_ms": 2000,
        "ai_timeout_seconds": 60,
        "http_5xx_rate": 0.01,
    }
    p95 = {name: values.get("p95") for name, values in latency_by_slo.items() if isinstance(values, dict)}
    steady_rate = round(steady_5xx / steady_total, 6) if steady_total else 0.0
    return {
        "profile": profile,
        "status": "ABORTED" if metrics.abort_reason else "COMPLETED",
        "virtual_users": users,
        "elapsed_seconds": round(time.time() - metrics.started_at, 2),
        "requests": metrics.requests,
        "statuses": dict(metrics.statuses),
        "warmup_statuses": dict(metrics.warmup_statuses),
        "cooldown_statuses": dict(metrics.cooldown_statuses),
        "failed_business_operations": metrics.operations_failed,
        "business_operations": metrics.business_operations,
        "warmup_business_operations": metrics.warmup_business_operations,
        "warmup_failed_business_operations": metrics.warmup_operations_failed,
        "cooldown_business_operations": metrics.cooldown_business_operations,
        "cooldown_failed_business_operations": metrics.cooldown_operations_failed,
        "steady_state_failed_business_operations": metrics.steady_operations_failed,
        "steady_state_business_operations": metrics.steady_business_operations,
        "failed_http_requests": metrics.failed_requests,
        "steady_state_failed_http_requests": metrics.steady_failed_requests,
        "timeouts": metrics.timeouts,
        "steady_state_timeouts": metrics.steady_timeouts,
        "http_5xx_rate_all_phases": round(five_xx / total, 6) if total else 0.0,
        "steady_state_http_5xx_rate": round(steady_5xx / steady_total, 6) if steady_total else 0.0,
        "steady_state_http_4xx_count": four_xx,
        "steady_state_http_429_count": four_twenty_nines,
        "steady_state_http_5xx_count": steady_5xx,
        "status_counts_steady_state": dict(metrics.steady_statuses),
        "latency_ms": {"p50": percentile(metrics.latencies_ms, 50), "p95": percentile(metrics.latencies_ms, 95), "p99": percentile(metrics.latencies_ms, 99)},
        "latency_by_slo_class_ms": latency_by_slo,
        "slo_results": {
            "auth_p95_le_200ms": p95.get("auth") is not None and p95["auth"] <= 200,
            "crud_p95_le_500ms": p95.get("crud") is not None and p95["crud"] <= 500,
            "analytics_p95_le_2s": p95.get("analytics") is not None and p95["analytics"] <= 2000,
            "steady_state_http_5xx_below_1pct": steady_rate < 0.01,
        },
        "category_requests": dict(metrics.categories),
        "read_write_request_counts": dict(metrics.read_write_operations),
        "resources": metrics.resource_samples,
        "estimated_max_ai_cost_usd": estimate,
        "ai_simulation": profile == "system-capacity",
        "abort_reason": metrics.abort_reason,
    }


async def execute(config: dict[str, Any], *, profile: str, user_count: int, ramp_seconds: int) -> dict[str, Any]:
    if type(ramp_seconds) is not int or not 1 <= ramp_seconds <= 3600:
        raise LoadConfigError("linear progressive ramp must be between 1 and 3600 seconds")
    allocation = distribute_users(user_count) if profile == "system-capacity" else {"tutor": user_count}
    categories = [category for category, count in allocation.items() for _ in range(count)]
    random.Random(20261201).shuffle(categories)
    think = config.get("think_time_seconds")
    if not isinstance(think, dict) or "min" not in think or "max" not in think:
        raise LoadConfigError("fixture must explicitly declare the accepted user think-time range")
    think_min, think_max = float(think["min"]), float(think["max"])
    if not 0 <= think_min <= think_max <= 60:
        raise LoadConfigError("think-time range must be ordered and bounded at 60 seconds")
    timeout = float(config.get("timeout_seconds", 15))
    if not 0.1 <= timeout <= 180:
        raise LoadConfigError("request timeout must be between 0.1 and 180 seconds")
    abort_rate = float((config.get("abort_thresholds") or {}).get("http_5xx_rate", 0.01))
    if not 0 < abort_rate <= 0.05:
        raise LoadConfigError("HTTP 5xx abort threshold must remain a strict low error threshold")
    metrics = Metrics(abort_5xx_rate=abort_rate)
    estimate = estimate_real_ai_cost(config) if profile == "real-ai" else None
    start = time.monotonic()
    if profile == "real-ai":
        end = int(config.get("real_ai_smoke_timeout_seconds", 90))
        if not 10 <= end <= 120:
            raise LoadConfigError("real-AI single-request window must be between 10 and 120 seconds")
        warmup_end, steady_end = 0, end
    else:
        warmup_end = ramp_seconds + 600
        steady_end = warmup_end + 1800
        end = steady_end + int(config.get("cooldown_seconds", 60))
    limits = httpx.Limits(max_connections=user_count + 16, max_keepalive_connections=user_count)
    abort_event = asyncio.Event()
    async with httpx.AsyncClient(limits=limits, follow_redirects=False, trust_env=False) as client:
        health = await client.get(config["base_url"].rstrip("/") + "/healthz", timeout=timeout)
        if health.status_code != 200:
            raise LoadConfigError("Gateway health check failed; workload was not started")

        async def monitor():
            while not abort_event.is_set():
                sample = _sample_resources(config)
                metrics.resource_samples.append(sample)
                if sample.get("abort"):
                    metrics.abort_reason = "host resource saturation threshold reached"
                    abort_event.set()
                    return
                await asyncio.sleep(5)

        async def virtual_user(index: int, category: str):
            user = config["users"][index]
            context: dict[str, Any] = {
                "base_url": config["base_url"].rstrip("/"),
                "web_origin": config["web_origin"].rstrip("/"),
                "fixture_dir": config["fixture_dir"],
                **(user.get("variables") or {}),
            }
            context["timeout_seconds"] = timeout
            await asyncio.sleep(ramp_seconds * index / max(user_count, 1))
            user_limits = httpx.Limits(max_connections=1, max_keepalive_connections=1)
            async with httpx.AsyncClient(
                limits=user_limits,
                follow_redirects=False,
                trust_env=False,
            ) as user_client:
                login_start = time.perf_counter()
                login_timeout = False
                try:
                    response = await user_client.post(
                        context["base_url"] + "/api/v1/auth/login",
                        json=_login_payload(user),
                        headers={"Origin": context["web_origin"]},
                        timeout=timeout,
                    )
                    login_payload = response.json() if response.status_code == 200 else {}
                    token = login_payload.get("access_token") if isinstance(login_payload, dict) else None
                    expires_in = login_payload.get("expires_in", 900) if isinstance(login_payload, dict) else 900
                    if type(expires_in) is not int or expires_in < 60:
                        token = None
                        expires_in = 900
                    login_status = response.status_code
                except httpx.TimeoutException:
                    login_status, token, login_timeout, expires_in = 0, None, True, 900
                except (httpx.HTTPError, ValueError):
                    login_status, token, expires_in = 0, None, 900
                login_elapsed = (time.perf_counter() - login_start) * 1000
                elapsed = time.monotonic() - start
                metrics.record("auth", login_status, login_elapsed, {200}, slo_class="auth", timed_out=login_timeout, warmup=elapsed < warmup_end, cooldown=elapsed >= steady_end)
                if not token:
                    metrics.record_business_operation(failed=True, warmup=elapsed < warmup_end, cooldown=elapsed >= steady_end)
                    await _logout_user(
                        user_client,
                        context,
                        metrics,
                        timeout=timeout,
                        warmup=elapsed < warmup_end,
                        cooldown=elapsed >= steady_end,
                    )
                    return
                metrics.record_business_operation(failed=False, warmup=elapsed < warmup_end, cooldown=elapsed >= steady_end)
                token_refresh_at = time.monotonic() + expires_in - 30
                context.update(user.get("variables") or {})
                context["completed_step_ids"] = set()
                while time.monotonic() - start < end and not abort_event.is_set():
                    if time.monotonic() >= token_refresh_at:
                        refresh_start = time.perf_counter()
                        refresh_timeout = False
                        try:
                            refreshed = await user_client.post(
                                context["base_url"] + "/api/v1/auth/refresh",
                                headers={"Origin": context["web_origin"]},
                                timeout=timeout,
                            )
                            refresh_payload = refreshed.json() if refreshed.status_code == 200 else {}
                            token = refresh_payload.get("access_token") if isinstance(refresh_payload, dict) else None
                            refresh_status = refreshed.status_code
                        except httpx.TimeoutException:
                            refresh_status, token, refresh_timeout = 0, None, True
                        except (httpx.HTTPError, ValueError):
                            refresh_status, token = 0, None
                        elapsed = time.monotonic() - start
                        metrics.record(
                            "auth",
                            refresh_status,
                            (time.perf_counter() - refresh_start) * 1000,
                            {200},
                            slo_class="auth",
                            timed_out=refresh_timeout,
                            warmup=elapsed < warmup_end,
                            cooldown=elapsed >= steady_end,
                        )
                        if not token:
                            metrics.record_business_operation(failed=True, warmup=elapsed < warmup_end, cooldown=elapsed >= steady_end)
                            await _logout_user(
                                user_client,
                                context,
                                metrics,
                                timeout=timeout,
                                warmup=elapsed < warmup_end,
                                cooldown=elapsed >= steady_end,
                            )
                            return
                        metrics.record_business_operation(failed=False, warmup=elapsed < warmup_end, cooldown=elapsed >= steady_end)
                        token_refresh_at = time.monotonic() + expires_in - 30
                    elapsed = time.monotonic() - start
                    warmup = elapsed < warmup_end
                    cooldown = elapsed >= steady_end
                    context["last_step_failed"] = False
                    for step in config["workflows"][category]:
                        if abort_event.is_set():
                            context["last_step_failed"] = True
                            break
                        step_id = step.get("step_id")
                        if step.get("once_per_vu") and step_id in context["completed_step_ids"]:
                            continue
                        succeeded = await _request_step(
                            user_client,
                            token,
                            step,
                            context,
                            category,
                            metrics,
                            warmup=warmup,
                            cooldown=cooldown,
                        )
                        if succeeded and step.get("once_per_vu"):
                            context["completed_step_ids"].add(step_id)
                        if metrics.abort_reason:
                            abort_event.set()
                            break
                        await asyncio.sleep(random.uniform(think_min, think_max))
                    metrics.record_business_operation(
                        failed=context.get("last_step_failed", False),
                        warmup=warmup,
                        cooldown=cooldown,
                    )
                    if profile == "real-ai":
                        break
                    if context.get("last_step_failed"):
                        await asyncio.sleep(max(think_min, 1.0))
                elapsed = time.monotonic() - start
                for step in config.get("teardown", {}).get(category, []):
                    await _request_step(
                        user_client,
                        token,
                        step,
                        context,
                        "cleanup",
                        metrics,
                        warmup=False,
                        cooldown=True,
                    )
                await _logout_user(
                    user_client,
                    context,
                    metrics,
                    timeout=timeout,
                    warmup=elapsed < warmup_end,
                    cooldown=elapsed >= steady_end,
                )

        monitor_task = asyncio.create_task(monitor())
        user_tasks = [asyncio.create_task(virtual_user(i, categories[i])) for i in range(user_count)]
        try:
            await asyncio.gather(*user_tasks)
        except BaseException:
            abort_event.set()
            for task in user_tasks:
                task.cancel()
            await asyncio.gather(*user_tasks, return_exceptions=True)
            raise
        finally:
            abort_event.set()
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
        cleanup = config.get("cleanup") or []
        if cleanup:
            service_token = config.get("cleanup_service_token")
            if not service_token:
                raise LoadConfigError("cleanup steps require an explicit Testing-only cleanup token")
            context = {"base_url": config["base_url"].rstrip("/"), "timeout_seconds": timeout, "fixture_dir": config["fixture_dir"]}
            for step in cleanup:
                await _request_step(client, service_token, step, context, "cleanup", metrics, warmup=False, cooldown=True)
    summary = summarize(metrics, profile=profile, users=user_count, estimate=estimate)
    summary["accepted_mix"] = allocation
    summary["warmup_seconds"] = 600
    summary["steady_state_seconds"] = 1800
    summary["ramp_seconds"] = ramp_seconds
    summary["slo_results"]["ai_request_timeout_le_60s"] = all(
        float(step.get("timeout_seconds", timeout)) <= 60
        for steps in config["workflows"].values()
        for step in steps
        if step["slo_class"] == "ai"
    )
    if summary["steady_state_http_5xx_rate"] > abort_rate and metrics.abort_reason is None:
        summary["status"] = "ABORTED"
        summary["abort_reason"] = "HTTP 5xx error rate exceeded configured abort threshold"
    return summary


def verify_controlled_ai_runtime() -> None:
    command = [
        "docker", "compose", "--project-name", "lumi-testing",
        "--env-file", str(ROOT / ".testing" / "testing.env"),
        "-f", str(ROOT / "compose.yaml"),
        "-f", str(ROOT / "compose.testing.yaml"),
        "--profile", "ai", "exec", "-T", "ai", "python", "-c",
        (
        "import asyncio,json; from app.config import Settings; from app.runtime.rag_runtime import RagRuntime; "
        "s=Settings(); r=RagRuntime(s); p=r.pipeline(); "
        "print(json.dumps({'testing':s.lumi_environment=='testing' and s.ai_environment=='testing',"
        "'enabled':s.ai_testing_controlled_generator_enabled,'disabled_external':s.llama_mode=='disabled' "
        "and s.llm_api_base is None and s.llm_api_key is None,"
        "'provider':p.generator.identity.get('adapter')})); asyncio.run(r.close())"
        ),
    ]
    try:
        result = subprocess.run(
            command, cwd=ROOT, capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise LoadConfigError("controlled Testing AI runtime could not be verified") from None
    if result.returncode:
        raise LoadConfigError("controlled Testing AI runtime is unavailable")
    try:
        status = json.loads(result.stdout.decode("utf-8").splitlines()[-1])
    except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
        raise LoadConfigError("controlled Testing AI runtime status is invalid") from None
    if (
        status.get("testing") is not True
        or status.get("enabled") is not True
        or status.get("disabled_external") is not True
        or status.get("provider") != "testing-controlled-grounded-generator-v1"
    ):
        raise LoadConfigError("system-capacity requires the keyless Testing-only provider with no external fallback")


def verify_openrouter_runtime() -> None:
    command = [
        "docker", "compose", "--project-name", "lumi-testing",
        "--env-file", str(ROOT / ".testing" / "testing.env"),
        "-f", str(ROOT / "compose.yaml"),
        "-f", str(ROOT / "compose.testing.yaml"),
        "-f", str(ROOT / "compose.testing.real-ai.yaml"),
        "--profile", "ai", "exec", "-T", "ai", "python", "-c",
        (
        "import json; from app.config import Settings; s=Settings(); "
        "print(json.dumps({'testing':s.lumi_environment=='testing' and s.ai_environment=='testing',"
        "'mode':s.llama_mode,'host':s.llm_api_base.host if s.llm_api_base else None,"
        "'model':s.llm_model,'provider':s.llm_openrouter_provider,"
        "'quota':s.ai_openrouter_provider_quota_verified,"
        "'billing':s.ai_openrouter_billing_safety_confirmed,'key_loaded':s.llm_api_key is not None}))"
        ),
    ]
    try:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise LoadConfigError("OpenRouter Testing runtime could not be verified") from None
    if result.returncode:
        raise LoadConfigError("OpenRouter Testing runtime is unavailable")
    try:
        status = json.loads(result.stdout.decode("utf-8").splitlines()[-1])
    except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
        raise LoadConfigError("OpenRouter Testing runtime status is invalid") from None
    if (
        status.get("testing") is not True
        or status.get("mode") != "openai_compatible"
        or status.get("host") != "openrouter.ai"
        or status.get("model") != "openai/gpt-5.5"
        or status.get("provider") != "openai/flex"
        or status.get("quota") is not True
        or status.get("billing") is not True
        or status.get("key_loaded") is not True
    ):
        raise LoadConfigError("real-AI runtime is not pinned to verified Testing GPT-5.5 Flex")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="ignored synthetic Testing fixture JSON")
    parser.add_argument("--profile", choices=("system-capacity", "real-ai"), required=True)
    parser.add_argument("--users", type=int, default=358)
    parser.add_argument("--ramp-seconds", type=int, default=600)
    parser.add_argument("--output", type=Path, default=ROOT / ".testing/load-results.json")
    args = parser.parse_args()
    try:
        if not args.output.resolve().is_relative_to((ROOT / ".testing").resolve()):
            raise LoadConfigError("load evidence output must remain inside the ignored Testing directory")
        config = load_config(args.config, profile=args.profile, user_count=args.users)
        if args.profile == "system-capacity":
            verify_controlled_ai_runtime()
        else:
            verify_openrouter_runtime()
        summary = asyncio.run(execute(config, profile=args.profile, user_count=args.users, ramp_seconds=args.ramp_seconds))
    except (LoadConfigError, OSError, KeyError, ValueError, httpx.HTTPError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
