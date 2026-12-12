import sqlite3
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from app.runtime.openrouter_budget import (
    OpenRouterBudget,
    OpenRouterBudgetError,
    _PostgresBudgetConnection,
)


def _budget(path: Path, cap: str = "2.50") -> OpenRouterBudget:
    return OpenRouterBudget(
        path,
        budget_usd=Decimal(cap),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=8,
        billing_safety_confirmed=True,
        provider_quota_verified=True,
        provider_rpm_limit=60,
        provider_tpm_limit=1_000_000,
    )


def _reserve(budget: OpenRouterBudget) -> str | None:
    try:
        return budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )
    except OpenRouterBudgetError:
        return None


def _verified_quota(rpm: int = 1, tpm: int = 20_000) -> dict:
    return {
        "provider_quota_verified": True,
        "provider_rpm_limit": rpm,
        "provider_tpm_limit": tpm,
        "billing_safety_confirmed": True,
    }


def test_postgres_schema_introspection_includes_migration_0009_billing_columns():
    adapter = _PostgresBudgetConnection(connection=None)

    columns = {
        row[1]
        for row in adapter.execute(
            "PRAGMA table_info(openrouter_budget_reservations)"
        ).fetchall()
    }

    assert {"billing_unit", "billable_units", "unit_price_usd"} <= columns


def test_budget_reservation_settlement_usage_and_persistence(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    budget = _budget(database_path)
    reservation = _reserve(budget)
    assert reservation is not None
    assert budget.snapshot()["reserved_usd"] == "0.004000000000"

    budget.settle(
        reservation,
        {
            "cost": "0.002125",
            "prompt_tokens": 710,
            "completion_tokens": 37,
            "completion_tokens_details": {"reasoning_tokens": 21},
        },
        provider="OpenAI",
    )
    snapshot = budget.snapshot()
    assert snapshot["spent_usd"] == "0.002125000000"
    assert snapshot["reserved_usd"] == "0E-12"
    assert snapshot["remaining_usd"] == "2.497875000000"
    assert snapshot["reservation_counts"] == {"SETTLED": 1}
    with budget._connection() as connection:
        recorded = connection.execute(
            "SELECT prompt_tokens,completion_tokens,reasoning_tokens,response_provider "
            "FROM openrouter_budget_reservations WHERE id=?",
            (reservation,),
        ).fetchone()
    assert recorded == (710, 37, 21, "OpenAI")

    restarted = _budget(database_path)
    assert restarted.snapshot()["spent_usd"] == "0.002125000000"


def test_concurrent_reservations_cannot_cross_budget_cap(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3", "0.020")
    with ThreadPoolExecutor(max_workers=16) as pool:
        reservations = list(pool.map(lambda _: _reserve(budget), range(24)))
    accepted = [reservation for reservation in reservations if reservation is not None]
    snapshot = budget.snapshot()
    assert len(accepted) == 5
    assert snapshot["reserved_usd"] == "0.020000000000"
    assert Decimal(snapshot["spent_usd"]) + Decimal(snapshot["reserved_usd"]) <= Decimal("0.020")


def test_small_billable_reservation_rounds_up(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    budget.reserve(
        max_prompt_tokens=1,
        max_completion_tokens=0,
        model="embedding-test",
        provider="test-provider",
        prompt_price_per_million="0.0000001",
        completion_price_per_million="0",
    )
    assert Decimal(budget.snapshot()["reserved_usd"]) == Decimal("0.000000000001")


def test_embedding_and_llm_share_budget_limit(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3", "0.004")
    reservation = _reserve(budget)
    assert reservation is not None
    with pytest.raises(OpenRouterBudgetError, match="exceed"):
        budget.reserve(
            max_prompt_tokens=100,
            max_completion_tokens=0,
            model="embedding-test",
            provider="embedding-provider",
            prompt_price_per_million="0.02",
            completion_price_per_million=0,
        )


def test_page_billing_unit_reserves_and_persists_exact_unit_ceiling(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3", "0.004")
    reservation = budget.reserve(
        max_prompt_tokens=1,
        max_completion_tokens=0,
        model="ocr-test",
        provider="ocr-provider",
        billing_unit="page",
        billable_units=1,
        price_per_unit_usd="0.003",
    )
    assert Decimal(budget.snapshot()["reserved_usd"]) == Decimal("0.003000000000")
    with budget._connection() as connection:
        row = connection.execute(
            "SELECT billing_unit,billable_units,unit_price_usd FROM openrouter_budget_reservations WHERE id=?",
            (reservation,),
        ).fetchone()
    assert row == ("page", "1", "0.003000000000")
    with pytest.raises(OpenRouterBudgetError, match="exceed"):
        budget.reserve(
            max_prompt_tokens=1,
            max_completion_tokens=0,
            model="ocr-test",
            provider="ocr-provider",
            billing_unit="page",
            billable_units=1,
            price_per_unit_usd="0.002",
        )


def test_rejected_422_attempt_releases_known_zero_cost_reservation(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None

    budget.reject(reservation, status_code=422)

    snapshot = budget.snapshot()
    assert snapshot["spent_usd"] == "0E-12"
    assert snapshot["reserved_usd"] == "0E-12"
    assert snapshot["reservation_counts"] == {"REJECTED": 1}
    assert _reserve(budget) is not None


def test_global_concurrency_cap_is_shared_and_rejection_releases_slot(tmp_path: Path):
    budget = OpenRouterBudget(
        tmp_path / "budget.sqlite3",
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        **_verified_quota(60, 1_000_000),
    )
    first = _reserve(budget)
    assert first is not None
    with pytest.raises(OpenRouterBudgetError, match="concurrent request limit"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )

    budget.reject(first, status_code=422)
    assert _reserve(budget) is not None


def test_requests_per_minute_cap_persists_and_counts_rejected_attempts(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    budget = OpenRouterBudget(
        database_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        **_verified_quota(),
    )
    first = _reserve(budget)
    assert first is not None
    budget.reject(first, status_code=400)

    with pytest.raises(OpenRouterBudgetError, match="requests-per-minute limit"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )

    restarted = OpenRouterBudget(
        database_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        **_verified_quota(),
    )
    assert restarted.snapshot()["max_requests_per_minute"] == 1
    with pytest.raises(OpenRouterBudgetError, match="requests-per-minute limit"):
        restarted.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )
    with restarted._connection() as connection:
        connection.execute(
            "UPDATE openrouter_budget_reservations SET created_at=0 WHERE id=?", (first,)
        )
    assert _reserve(restarted) is not None


def test_unverified_provider_quota_blocks_inference_before_any_reservation(tmp_path: Path):
    budget = OpenRouterBudget(
        tmp_path / "budget.sqlite3",
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        billing_safety_confirmed=True,
    )

    with pytest.raises(OpenRouterBudgetError, match="rate limits"):
        budget.reserve(
            max_prompt_tokens=1024,
            max_completion_tokens=64,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )
    assert budget.snapshot()["reservation_counts"] == {}


def test_explicit_local_rate_limits_bound_openrouter_when_provider_has_no_plan_quota(tmp_path: Path):
    budget = OpenRouterBudget(
        tmp_path / "budget.sqlite3",
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        local_rate_limits_enforced=True,
        provider_quota_verified=False,
        provider_rpm_limit=1,
        provider_tpm_limit=1100,
        billing_safety_confirmed=True,
    )
    reservation = _reserve(budget)
    assert reservation is not None
    assert budget.snapshot()["provider_quota_verified"] is False
    assert budget.snapshot()["local_rate_limits_enforced"] is True
    budget.reject(reservation, status_code=422)
    with pytest.raises(OpenRouterBudgetError, match="requests-per-minute limit"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )


def test_unknown_usage_halts_spending_and_keeps_reservation(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None

    budget.mark_unknown(reservation, reason="request_timeout")

    snapshot = budget.snapshot()
    assert snapshot["halted"] is True
    assert snapshot["reserved_usd"] == "0.004000000000"
    assert snapshot["reservation_counts"] == {"UNKNOWN": 1}
    with pytest.raises(OpenRouterBudgetError, match="operator reconciliation"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )


def test_operator_reconciles_unknown_usage_from_verified_provider_evidence(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None
    budget.mark_unknown(reservation, reason="request_timeout")

    assert _reserve(budget) is None

    budget.reconcile_unknown(
        reservation,
        operator_reference="provider-activity-123",
        actual_cost="0.002",
        provider="OpenAI",
        prompt_tokens=800,
        completion_tokens=40,
        reasoning_tokens=10,
    )

    snapshot = budget.snapshot()
    assert snapshot["halted"] is False
    assert snapshot["spent_usd"] == "0.002000000000"
    assert snapshot["reserved_usd"] == "0E-12"
    assert snapshot["reservation_counts"] == {"SETTLED": 1}
    with budget._connection() as connection:
        audit = connection.execute(
            "SELECT reconciled_by,reconciliation_note FROM openrouter_budget_reservations WHERE id=?",
            (reservation,),
        ).fetchone()
    assert audit == ("provider-activity-123", "operator_verified_usage")


def test_operator_corrects_settled_cost_from_provider_generation_evidence(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None
    budget.settle(
        reservation,
        {"cost": "0.001", "prompt_tokens": 100, "completion_tokens": 20},
        provider="OpenRouter",
    )

    budget.reconcile_settled_cost(
        reservation,
        operator_reference="openrouter-generation-gen-123",
        actual_cost="0.0014",
        provider="DeepInfra",
        prompt_tokens=120,
        completion_tokens=30,
    )

    assert budget.snapshot()["spent_usd"] == "0.001400000000"
    assert budget.snapshot()["halted"] is False
    with budget._connection() as connection:
        audit = connection.execute(
            "SELECT actual_usd,response_provider,prompt_tokens,completion_tokens,reconciled_by,reconciliation_note "
            "FROM openrouter_budget_reservations WHERE id=?",
            (reservation,),
        ).fetchone()
    assert audit == (
        "0.001400000000",
        "DeepInfra",
        120,
        30,
        "openrouter-generation-gen-123",
        "provider_verified_settled_cost_adjustment",
    )


def test_settled_cost_reconciliation_halts_if_actual_exceeds_budget(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3", cap="0.01")
    reservation = _reserve(budget)
    assert reservation is not None
    budget.settle(
        reservation,
        {"cost": "0.001", "prompt_tokens": 100, "completion_tokens": 20},
        provider="OpenRouter",
    )

    with pytest.raises(OpenRouterBudgetError, match="exceeded reservation or cap"):
        budget.reconcile_settled_cost(
            reservation,
            operator_reference="openrouter-generation-gen-overrun",
            actual_cost="0.02",
            provider="DeepInfra",
            prompt_tokens=100,
            completion_tokens=20,
        )

    assert budget.snapshot()["spent_usd"] == "0.020000000000"
    assert budget.snapshot()["halted"] is True


def test_operator_no_charge_reconciliation_requires_explicit_confirmation(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None
    budget.mark_unknown(reservation, reason="request_timeout")

    with pytest.raises(OpenRouterBudgetError, match="actual cost or explicit no-charge"):
        budget.reconcile_unknown(reservation, operator_reference="incident-123")

    budget.reconcile_unknown(
        reservation,
        operator_reference="incident-123",
        confirmed_no_charge=True,
    )
    snapshot = budget.snapshot()
    assert snapshot["halted"] is False
    assert snapshot["spent_usd"] == "0E-12"
    assert snapshot["reserved_usd"] == "0E-12"
    assert snapshot["reservation_counts"] == {"REJECTED": 1}


def test_operator_reconciliation_keeps_budget_held_when_another_unknown_remains(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    first = _reserve(budget)
    assert first is not None
    second = _reserve(budget)
    assert second is not None
    budget.mark_unknown(first, reason="timeout_one")
    budget.mark_unknown(second, reason="timeout_two")
    budget.reconcile_unknown(
        first,
        operator_reference="provider-activity-first",
        confirmed_no_charge=True,
    )
    assert budget.snapshot()["halted"] is True
    assert budget.snapshot()["reservation_counts"] == {"REJECTED": 1, "UNKNOWN": 1}


def test_budget_database_failure_blocks_request_before_reservation(tmp_path: Path, monkeypatch):
    budget = _budget(tmp_path / "budget.sqlite3")
    original_connect = budget._connect

    def fail_connect():
        raise sqlite3.OperationalError("database unavailable")

    monkeypatch.setattr(budget, "_connect", fail_connect)
    with pytest.raises(OpenRouterBudgetError, match="ledger is unavailable"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )

    monkeypatch.setattr(budget, "_connect", original_connect)
    assert budget.snapshot()["reservation_counts"] == {}


def test_budget_insert_transaction_failure_rolls_back_reservation_and_spend(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    with budget._connection() as connection:
        connection.execute(
            "CREATE TRIGGER fail_budget_insert BEFORE INSERT ON openrouter_budget_reservations "
            "BEGIN SELECT RAISE(ABORT, 'simulated storage failure'); END"
        )

    with pytest.raises(OpenRouterBudgetError, match="ledger is unavailable"):
        budget.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )

    with budget._connection() as connection:
        connection.execute("DROP TRIGGER fail_budget_insert")
    assert budget.snapshot()["reserved_usd"] == "0E-12"
    assert budget.snapshot()["reservation_counts"] == {}


def test_known_retry_uses_a_new_reservation_and_counts_both_attempts(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    budget = OpenRouterBudget(
        database_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=2,
        **_verified_quota(rpm=2, tpm=40_000),
    )
    first = _reserve(budget)
    assert first is not None
    budget.reject(first, status_code=422)  # explicit known pre-execution rejection
    second = _reserve(budget)
    assert second is not None and second != first
    assert budget.snapshot()["reservation_counts"] == {"REJECTED": 1, "RESERVED": 1}


def test_429_is_uncertain_and_cannot_release_reserved_spend(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None

    budget.reject(reservation, status_code=429)

    snapshot = budget.snapshot()
    assert snapshot["halted"] is True
    assert snapshot["reserved_usd"] == "0.004000000000"
    assert snapshot["reservation_counts"] == {"UNKNOWN": 1}


def test_repeated_submission_is_accounted_as_two_provider_attempts(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    first = _reserve(budget)
    second = _reserve(budget)

    assert first is not None and second is not None and first != second
    assert budget.snapshot()["reservation_counts"] == {"RESERVED": 2}


def test_missing_provider_cost_halts_instead_of_assuming_zero(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None

    with pytest.raises(OpenRouterBudgetError, match="held for reconciliation"):
        budget.settle(reservation, {"prompt_tokens": 15, "completion_tokens": 4}, provider="OpenAI")

    snapshot = budget.snapshot()
    assert snapshot["halted"] is True
    assert snapshot["spent_usd"] == "0E-12"
    assert snapshot["reserved_usd"] == "0.004000000000"


def test_restart_turns_old_inflight_reservation_into_durable_hold(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    budget = _budget(database_path)
    reservation = _reserve(budget)
    assert reservation is not None
    with budget._connection() as connection:
        connection.execute(
            "UPDATE openrouter_budget_reservations SET created_at=0 WHERE id=?",
            (reservation,),
        )

    restarted = _budget(database_path)
    with pytest.raises(OpenRouterBudgetError, match="operator reconciliation"):
        restarted.reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )
    assert restarted.snapshot()["reservation_counts"] == {"UNKNOWN": 1}
    assert restarted.snapshot()["reserved_usd"] == "0.004000000000"


def test_budget_cap_cannot_be_changed_on_restart(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    _budget(database_path, "2.50")
    with pytest.raises(OpenRouterBudgetError, match="global OpenRouter budget cap cannot be changed"):
        _budget(database_path, "2.49")


def test_bounded_profile_limit_reconciliation_preserves_spend_and_requires_no_unknown_usage(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    smoke = OpenRouterBudget(
        database_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        **_verified_quota(),
    )
    settled = _reserve(smoke)
    assert settled is not None
    smoke.settle(settled, {"cost": "0.001", "prompt_tokens": 100, "completion_tokens": 20}, provider="OpenAI")

    with pytest.raises(OpenRouterBudgetError, match="operator reconciliation required"):
        OpenRouterBudget(
            database_path,
            budget_usd=Decimal("2.50"),
            prompt_price_per_million=Decimal("2.50"),
            completion_price_per_million=Decimal("15.00"),
            max_concurrent_requests=2,
            max_requests_per_minute=2,
            **_verified_quota(3, 50_000),
        )
    bounded = OpenRouterBudget(
        database_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=2,
        max_requests_per_minute=2,
        **_verified_quota(3, 50_000),
        reconcile_limits=True,
    )
    assert bounded.snapshot()["spent_usd"] == "0.001000000000"
    assert bounded.snapshot()["max_concurrent_requests"] == 2
    assert bounded.snapshot()["max_requests_per_minute"] == 2

    held_path = tmp_path / "held.sqlite3"
    held = OpenRouterBudget(
        held_path,
        budget_usd=Decimal("2.50"),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        **_verified_quota(),
    )
    reservation = _reserve(held)
    assert reservation is not None
    held.mark_unknown(reservation, reason="provider_timeout")
    with pytest.raises(OpenRouterBudgetError, match="usage requires reconciliation"):
        OpenRouterBudget(
            held_path,
            budget_usd=Decimal("2.50"),
            prompt_price_per_million=Decimal("2.50"),
            completion_price_per_million=Decimal("15.00"),
            max_concurrent_requests=2,
            max_requests_per_minute=2,
            **_verified_quota(3, 50_000),
            reconcile_limits=True,
        )


def test_existing_ledger_adds_persistent_rpm_cap_without_resetting_spend(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE openrouter_budget_state ("
            "singleton INTEGER PRIMARY KEY, budget_usd TEXT NOT NULL, "
            "max_concurrent_requests INTEGER NOT NULL, spent_usd TEXT NOT NULL, "
            "reserved_usd TEXT NOT NULL, halted INTEGER NOT NULL, halt_reason TEXT, "
            "alert_level INTEGER NOT NULL, updated_at REAL NOT NULL)"
        )
        connection.execute(
            "INSERT INTO openrouter_budget_state VALUES (1,'2.50',1,'0.010000000000',"
            "'0','0',NULL,0,0)"
        )

    def reopen() -> OpenRouterBudget:
        return OpenRouterBudget(
            database_path,
            budget_usd=Decimal("2.50"),
            prompt_price_per_million=Decimal("2.50"),
            completion_price_per_million=Decimal("15.00"),
            max_concurrent_requests=1,
            max_requests_per_minute=1,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        migrated_instances = list(pool.map(lambda _: reopen(), range(2)))
    for migrated in migrated_instances:
        snapshot = migrated.snapshot()
        assert snapshot["spent_usd"] == "0.010000000000"
        assert snapshot["max_requests_per_minute"] == 1
        assert snapshot["provider_quota_verified"] is False


def test_first_start_concurrent_api_worker_initialization_shares_one_ledger(tmp_path: Path):
    database_path = tmp_path / "budget.sqlite3"

    def initialize() -> OpenRouterBudget:
        return OpenRouterBudget(
            database_path,
            budget_usd=Decimal("2.50"),
            prompt_price_per_million=Decimal("2.50"),
            completion_price_per_million=Decimal("15.00"),
            max_concurrent_requests=1,
            max_requests_per_minute=1,
            **_verified_quota(),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        budgets = list(pool.map(lambda _: initialize(), range(2)))
    assert all(budget.snapshot()["spent_usd"] == "0E-12" for budget in budgets)
    assert _reserve(budgets[0]) is not None
    with pytest.raises(OpenRouterBudgetError, match="concurrent request limit"):
        budgets[1].reserve(
            max_prompt_tokens=1000,
            max_completion_tokens=100,
            model="openai/gpt-5.5",
            provider="openai/flex",
        )
