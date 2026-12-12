import json

import pytest

from tasks.testing.load_test import (
    LoadConfigError,
    Metrics,
    distribute_users,
    estimate_real_ai_cost,
    load_config,
    summarize,
)


def test_accepted_358_user_mix_is_deterministic_and_sums_exactly():
    allocation = distribute_users(358)

    assert allocation == {
        "classroom": 125,
        "document": 72,
        "practice_assignment": 89,
        "tutor": 54,
        "notification": 18,
    }
    assert sum(allocation.values()) == 358


def test_real_ai_cost_estimate_includes_max_input_and_output_for_all_calls():
    cost = estimate_real_ai_cost(
        {
            "real_ai": {
                "billing_safety_confirmed": True,
                "model": "openai/gpt-5.5",
                "provider": "openai/flex",
                "provider_quota_verified": True,
                "provider_rpm_limit": 1,
                "provider_tpm_limit": 20_000,
                "planned_requests_per_minute": 1,
                "local_ledger_requests_per_minute": 1,
                "max_inference_requests": 10,
                "max_input_tokens_per_request": 1024,
                "max_output_tokens_per_request": 64,
                "estimated_cost_usd": 0.04,
            }
        }
    )

    assert cost == pytest.approx(0.0352)


def test_real_ai_load_fails_closed_without_billing_or_quota_confirmation():
    base = {
        "model": "openai/gpt-5.5",
        "provider": "openai/flex",
        "provider_quota_verified": True,
        "provider_rpm_limit": 1,
        "provider_tpm_limit": 20_000,
        "planned_requests_per_minute": 1,
        "local_ledger_requests_per_minute": 1,
        "max_inference_requests": 1,
        "max_input_tokens_per_request": 1024,
        "max_output_tokens_per_request": 64,
        "estimated_cost_usd": 0.01,
    }
    with pytest.raises(LoadConfigError, match="confirmed disabled auto-topup"):
        estimate_real_ai_cost({"real_ai": base})
    with pytest.raises(LoadConfigError, match="upstream provider quota"):
        estimate_real_ai_cost({"real_ai": {**base, "billing_safety_confirmed": True, "provider_quota_verified": False}})


def test_load_fixture_cannot_be_read_from_a_non_testing_path(tmp_path):
    with pytest.raises(LoadConfigError, match="ignored Testing directory"):
        load_config(tmp_path / "fixture.json", profile="system-capacity", user_count=25)


def test_load_fixture_requires_loopback_web_origin_and_explicit_read_write_steps(tmp_path, monkeypatch):
    testing_dir = tmp_path / ".testing"
    testing_dir.mkdir()
    monkeypatch.setattr("tasks.testing.load_test.ROOT", tmp_path)
    step = {
        "method": "GET",
        "path": "/api/v1/classes",
        "slo_class": "crud",
        "operation": "read",
        "expected_status": [200],
    }
    fixture = {
        "base_url": "http://127.0.0.1:8080",
        "web_origin": "http://127.0.0.1:8080",
        "ai_dependency_mode": "controlled",
        "controlled_ai_ready": True,
        "controlled_ai_readiness": {
            "ready": True,
            "provider": "testing-controlled-grounded-generator-v1",
            "active_document_version_id": "version-2",
            "citation_source_ids": ["version-2"],
            "source_revalidation_verified": True,
        },
        "think_time_seconds": {"min": 1, "max": 3},
        "users": [{
            "username": "synthetic_student",
            "password": "fixture-only",
            "variables": {"document_version_id": "version-2"},
        }],
        "workflows": {name: [step] for name in (
            "classroom", "document", "practice_assignment", "tutor", "notification"
        )},
    }
    fixture["workflows"]["tutor"] = [{
        "method": "POST",
        "path": "/api/v1/tutor/conversations/conversation-test/messages",
        "slo_class": "ai",
        "operation": "write",
        "body": {"operation": "ASK", "text": "synthetic test query"},
        "expected_status": [200],
    }]
    fixture_path = testing_dir / "load-fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")

    loaded = load_config(fixture_path, profile="system-capacity", user_count=1)
    assert loaded["web_origin"] == fixture["web_origin"]

    del fixture["web_origin"]
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(LoadConfigError, match="loopback Testing WEB_ORIGIN"):
        load_config(fixture_path, profile="system-capacity", user_count=1)

    fixture["web_origin"] = "http://127.0.0.1:8080"
    fixture["users"] = [{
        "email": "synthetic@example.test",
        "username": "synthetic_student",
        "password": "fixture-only",
    }]
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    with pytest.raises(LoadConfigError, match="exactly one email or username"):
        load_config(fixture_path, profile="system-capacity", user_count=1)


def test_system_capacity_load_blocks_without_a_healthy_controlled_ai_runtime(tmp_path, monkeypatch):
    testing_dir = tmp_path / ".testing"
    testing_dir.mkdir()
    monkeypatch.setattr("tasks.testing.load_test.ROOT", tmp_path)
    workflows = {
        name: [{"method": "GET", "path": "/api/v1/classes", "slo_class": "crud", "operation": "read", "expected_status": [200]}]
        for name in ("classroom", "document", "practice_assignment", "tutor", "notification")
    }
    workflows["tutor"] = [{
        "method": "POST",
        "path": "/api/v1/tutor/conversations/fixture/messages",
        "slo_class": "ai",
        "operation": "write",
        "expected_status": [200],
    }]
    fixture = {
        "base_url": "http://127.0.0.1:8080",
        "web_origin": "http://127.0.0.1:8080",
        "ai_dependency_mode": "controlled",
        "controlled_ai_ready": False,
        "think_time_seconds": {"min": 1, "max": 2},
        "users": [{"username": "synthetic", "password": "fixture-only"}],
        "workflows": workflows,
    }
    path = testing_dir / "fixture.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")

    with pytest.raises(LoadConfigError, match="controlled AI runtime health confirmation"):
        load_config(path, profile="system-capacity", user_count=1)


def test_controlled_ai_runtime_probe_rejects_real_provider_configuration(monkeypatch):
    from types import SimpleNamespace

    from tasks.testing.load_test import verify_controlled_ai_runtime

    monkeypatch.setattr(
        "tasks.testing.load_test.subprocess.run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=b'{"testing":false,"enabled":false,"disabled_external":false,"provider":"openrouter"}',
        ),
    )

    with pytest.raises(LoadConfigError, match="keyless Testing-only provider"):
        verify_controlled_ai_runtime()


def test_real_ai_profile_is_one_openrouter_request_and_cannot_reuse_controlled_profile(tmp_path, monkeypatch):
    testing_dir = tmp_path / ".testing"
    testing_dir.mkdir()
    monkeypatch.setattr("tasks.testing.load_test.ROOT", tmp_path)
    workflow = {
        name: [{"method": "GET", "path": "/api/v1/classes", "slo_class": "crud", "operation": "read", "expected_status": [200]}]
        for name in ("classroom", "document", "practice_assignment", "tutor", "notification")
    }
    workflow["tutor"] = [{
        "method": "POST",
        "path": "/api/v1/tutor/conversations/c-test/messages",
        "slo_class": "ai",
        "operation": "write",
        "timeout_seconds": 60,
        "expected_status": [200],
    }]
    config = {
        "base_url": "http://127.0.0.1:8080",
        "web_origin": "http://127.0.0.1:8080",
        "ai_dependency_mode": "openrouter",
        "users": [{
            "role": "STUDENT",
            "username": "synthetic_tutor",
            "password": "fixture-only",
            "variables": {"conversation_id": "c-test", "document_version_id": "v2"},
        }],
        "workflows": workflow,
        "real_ai_source_readiness": {
            "ready": True,
            "active_document_version_id": "v2",
            "source_authorized": True,
            "paid_inference_invoked": False,
        },
        "real_ai": {
            "billing_safety_confirmed": True,
            "model": "openai/gpt-5.5",
            "provider": "openai/flex",
            "provider_quota_verified": True,
            "provider_rpm_limit": 1,
            "provider_tpm_limit": 20_000,
            "planned_requests_per_minute": 1,
            "local_ledger_requests_per_minute": 1,
            "max_inference_requests": 1,
            "max_input_tokens_per_request": 1024,
            "max_output_tokens_per_request": 64,
            "estimated_cost_usd": 0.01,
        },
    }
    path = testing_dir / "load-fixture-real-ai.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    loaded = load_config(path, profile="real-ai", user_count=1)
    assert loaded["ai_dependency_mode"] == "openrouter"

    config["ai_dependency_mode"] = "controlled"
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(LoadConfigError, match="accepted OpenRouter route"):
        load_config(path, profile="real-ai", user_count=1)


def test_metrics_separate_warmup_steady_cooldown_and_abort_on_5xx():
    metrics = Metrics(abort_5xx_rate=0.01)
    metrics.record("auth", 200, 100, {200}, slo_class="auth", warmup=True)
    for index in range(100):
        status = 503 if index < 2 else 200
        metrics.record("classroom", status, 300, {200}, slo_class="crud")
    metrics.record("classroom", 200, 200, {200}, slo_class="crud", cooldown=True)

    summary = summarize(metrics, profile="system-capacity", users=358, estimate=None)
    assert metrics.abort_reason == "steady-state HTTP 5xx rate exceeded abort threshold"
    assert summary["warmup_statuses"] == {"200": 1}
    assert summary["cooldown_statuses"] == {"200": 1}
    assert summary["steady_state_http_5xx_rate"] == 0.02
    assert summary["latency_ms"]["p95"] == 300

    metrics.record_business_operation(failed=True, warmup=False, cooldown=False)
    assert metrics.operations_failed == 1
    assert metrics.steady_operations_failed == 1
    assert summary["read_write_request_counts"] == {}


def test_metrics_count_read_write_and_request_failures_separately_from_business_flows():
    metrics = Metrics()
    metrics.record("document", 201, 100, {201}, slo_class="crud", operation="write")
    metrics.record("document", 503, 500, {200}, slo_class="crud", operation="read")
    metrics.record_business_operation(failed=True, warmup=False, cooldown=False)

    summary = summarize(metrics, profile="system-capacity", users=1, estimate=None)
    assert summary["read_write_request_counts"] == {"write": 1, "read": 1}
    assert summary["failed_http_requests"] == 1
    assert summary["failed_business_operations"] == 1
