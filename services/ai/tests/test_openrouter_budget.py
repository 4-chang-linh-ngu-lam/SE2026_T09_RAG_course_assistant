import sqlite3
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

import pytest

from app.runtime.openrouter_budget import OpenRouterBudget, OpenRouterBudgetError


def _budget(path: Path, cap: str = "2.50") -> OpenRouterBudget:
    return OpenRouterBudget(
        path,
        budget_usd=Decimal(cap),
        prompt_price_per_million=Decimal("2.50"),
        completion_price_per_million=Decimal("15.00"),
        max_concurrent_requests=8,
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


def test_rejected_429_attempt_releases_known_zero_cost_reservation(tmp_path: Path):
    budget = _budget(tmp_path / "budget.sqlite3")
    reservation = _reserve(budget)
    assert reservation is not None

    budget.reject(reservation, status_code=429)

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

    budget.reject(first, status_code=429)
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
    with pytest.raises(OpenRouterBudgetError, match="differ from configuration"):
        _budget(database_path, "2.49")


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
