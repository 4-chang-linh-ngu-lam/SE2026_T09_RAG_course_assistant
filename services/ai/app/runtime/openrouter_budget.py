"""Durable local spend reservations for OpenRouter inference attempts."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections.abc import Mapping
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger("app.openrouter_budget")
_USD_PER_MILLION = Decimal(1_000_000)
_STALE_RESERVATION_SECONDS = 900


class OpenRouterBudgetError(ValueError):
    """A paid OpenRouter request must not proceed or its cost needs reconciliation."""


def _money(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise OpenRouterBudgetError("OpenRouter cost value is invalid")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise OpenRouterBudgetError("OpenRouter cost value is invalid") from None
    if not amount.is_finite() or amount < 0:
        raise OpenRouterBudgetError("OpenRouter cost value is invalid")
    return amount.quantize(Decimal("0.000000000001"))


class OpenRouterBudget:
    """Cross-process budget gate shared by API and worker via their named AI volume."""

    def __init__(
        self,
        database_path: Path,
        *,
        budget_usd: Decimal,
        prompt_price_per_million: Decimal,
        completion_price_per_million: Decimal,
        max_concurrent_requests: int = 1,
        max_requests_per_minute: int = 60,
    ) -> None:
        self.database_path = Path(database_path)
        self.budget_usd = _money(budget_usd)
        self.prompt_price = _money(prompt_price_per_million)
        self.completion_price = _money(completion_price_per_million)
        self.max_concurrent_requests = max_concurrent_requests
        self.max_requests_per_minute = max_requests_per_minute
        if self.budget_usd <= 0 or self.prompt_price <= 0 or self.completion_price <= 0:
            raise OpenRouterBudgetError("OpenRouter budget and prices must be positive")
        if type(max_concurrent_requests) is not int or not 1 <= max_concurrent_requests <= 8:
            raise OpenRouterBudgetError("OpenRouter concurrency cap must be between 1 and 8")
        if type(max_requests_per_minute) is not int or not 1 <= max_requests_per_minute <= 60:
            raise OpenRouterBudgetError("OpenRouter requests-per-minute cap must be between 1 and 60")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        except sqlite3.Error:
            raise OpenRouterBudgetError("OpenRouter budget ledger is unavailable; inference is blocked") from None
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS openrouter_budget_state (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    budget_usd TEXT NOT NULL,
                    max_concurrent_requests INTEGER NOT NULL,
                    max_requests_per_minute INTEGER NOT NULL DEFAULT 1,
                    spent_usd TEXT NOT NULL,
                    reserved_usd TEXT NOT NULL,
                    halted INTEGER NOT NULL DEFAULT 0,
                    halt_reason TEXT,
                    alert_level INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS openrouter_budget_reservations (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK (status IN ('RESERVED','SETTLED','REJECTED','UNKNOWN')),
                    estimate_usd TEXT NOT NULL,
                    actual_usd TEXT,
                    model TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    response_provider TEXT,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    http_status INTEGER,
                    reason TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            state_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(openrouter_budget_state)")
            }
            if "max_requests_per_minute" not in state_columns:
                connection.execute(
                    "ALTER TABLE openrouter_budget_state "
                    "ADD COLUMN max_requests_per_minute INTEGER NOT NULL DEFAULT 1"
                )
            connection.commit()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT budget_usd,max_concurrent_requests,max_requests_per_minute "
                "FROM openrouter_budget_state WHERE singleton=1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO openrouter_budget_state "
                    "(singleton,budget_usd,max_concurrent_requests,max_requests_per_minute," 
                    "spent_usd,reserved_usd,updated_at) VALUES (1,?,?,?,?,?,?)",
                    (
                        str(self.budget_usd),
                        self.max_concurrent_requests,
                        self.max_requests_per_minute,
                        "0",
                        "0",
                        time.time(),
                    ),
                )
            elif (
                _money(row[0]) != self.budget_usd
                or row[1] != self.max_concurrent_requests
                or row[2] != self.max_requests_per_minute
            ):
                connection.rollback()
                raise OpenRouterBudgetError(
                    "Persisted OpenRouter budget or request limits differ from configuration; operator reconciliation required"
                )
            connection.commit()
        if os.name == "posix":
            os.chmod(self.database_path, 0o600)

    @staticmethod
    def _recover_stale(connection: sqlite3.Connection, now: float) -> bool:
        threshold = now - _STALE_RESERVATION_SECONDS
        stale = connection.execute(
            "SELECT id FROM openrouter_budget_reservations "
            "WHERE status='RESERVED' AND created_at < ?",
            (threshold,),
        ).fetchall()
        if not stale:
            return False
        connection.execute(
            "UPDATE openrouter_budget_reservations "
            "SET status='UNKNOWN', reason='stale_inflight_requires_reconciliation', updated_at=? "
            "WHERE status='RESERVED' AND created_at < ?",
            (now, threshold),
        )
        connection.execute(
            "UPDATE openrouter_budget_state SET halted=1, "
            "halt_reason='stale_inflight_requires_reconciliation', updated_at=? WHERE singleton=1",
            (now,),
        )
        return True

    def reserve(
        self,
        *,
        max_prompt_tokens: int,
        max_completion_tokens: int,
        model: str,
        provider: str,
    ) -> str:
        if (
            type(max_prompt_tokens) is not int
            or max_prompt_tokens < 0
            or type(max_completion_tokens) is not int
            or max_completion_tokens < 0
            or not model
            or not provider
        ):
            raise OpenRouterBudgetError("OpenRouter reservation parameters are invalid")
        estimate = (
            Decimal(max_prompt_tokens) * self.prompt_price
            + Decimal(max_completion_tokens) * self.completion_price
        ) / _USD_PER_MILLION
        estimate = estimate.quantize(Decimal("0.000000000001"))
        reservation_id = str(uuid4())
        now = time.time()
        thresholds: list[int] = []
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._recover_stale(connection, now):
                connection.commit()
                raise OpenRouterBudgetError(
                    "Stale OpenRouter in-flight usage requires operator reconciliation"
                )
            state = connection.execute(
                "SELECT budget_usd,spent_usd,reserved_usd,halted,alert_level,halt_reason "
                "FROM openrouter_budget_state WHERE singleton=1"
            ).fetchone()
            if state is None:
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter budget state is unavailable")
            limit, spent, reserved, halted, alert_level = (
                _money(state[0]),
                _money(state[1]),
                _money(state[2]),
                state[3],
                state[4],
            )
            if halted:
                connection.rollback()
                raise OpenRouterBudgetError(
                    "OpenRouter budget is held for operator reconciliation"
                )
            in_flight = connection.execute(
                "SELECT count(*) FROM openrouter_budget_reservations WHERE status='RESERVED'"
            ).fetchone()[0]
            if in_flight >= self.max_concurrent_requests:
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter concurrent request limit is active")
            recent_requests = connection.execute(
                "SELECT count(*) FROM openrouter_budget_reservations WHERE created_at >= ?",
                (now - 60,),
            ).fetchone()[0]
            if recent_requests >= self.max_requests_per_minute:
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter requests-per-minute limit is active")
            if spent + reserved + estimate > limit:
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter budget reservation would exceed the configured cap")

            projected = spent + reserved + estimate
            for level in (50, 75, 90):
                if level > alert_level and projected >= limit * Decimal(level) / Decimal(100):
                    thresholds.append(level)
                    alert_level = level
            connection.execute(
                "INSERT INTO openrouter_budget_reservations "
                "(id,status,estimate_usd,model,provider,created_at,updated_at) "
                "VALUES (?,'RESERVED',?,?,?,?,?)",
                (reservation_id, str(estimate), model, provider, now, now),
            )
            connection.execute(
                "UPDATE openrouter_budget_state SET reserved_usd=?,alert_level=?,updated_at=? "
                "WHERE singleton=1",
                (str(reserved + estimate), alert_level, now),
            )
            connection.commit()
        for level in thresholds:
            logger.warning("openrouter_budget_threshold percent=%s", level)
        return reservation_id

    def reject(self, reservation_id: str, *, status_code: int) -> None:
        if status_code not in {400, 401, 402, 403, 404, 422, 429}:
            self.mark_unknown(reservation_id, reason=f"unclassified_http_{status_code}")
            return
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status,estimate_usd FROM openrouter_budget_reservations WHERE id=?",
                (reservation_id,),
            ).fetchone()
            if row is None or row[0] != "RESERVED":
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter retry reservation is not active")
            connection.execute(
                "UPDATE openrouter_budget_reservations SET status='REJECTED',actual_usd='0', "
                "http_status=?,updated_at=? WHERE id=?",
                (status_code, now, reservation_id),
            )
            connection.execute(
                "UPDATE openrouter_budget_state SET reserved_usd=?,updated_at=? WHERE singleton=1",
                (str(max(Decimal(0), _money(self._state(connection)[2]) - _money(row[1]))), now),
            )
            connection.commit()

    def mark_unknown(self, reservation_id: str, *, reason: str) -> None:
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status FROM openrouter_budget_reservations WHERE id=?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter reservation is missing")
            if row[0] == "RESERVED":
                connection.execute(
                    "UPDATE openrouter_budget_reservations SET status='UNKNOWN',reason=?,updated_at=? WHERE id=?",
                    (reason[:80], now, reservation_id),
                )
                connection.execute(
                    "UPDATE openrouter_budget_state SET halted=1,halt_reason=?,updated_at=? WHERE singleton=1",
                    (reason[:80], now),
                )
            connection.commit()
        logger.error("openrouter_budget_unknown_usage reason=%s", reason[:80])

    def settle(self, reservation_id: str, usage: Mapping, *, provider: str | None) -> None:
        if not isinstance(usage, Mapping):
            self.mark_unknown(reservation_id, reason="usage_object_missing")
            raise OpenRouterBudgetError("OpenRouter usage is unavailable; budget held for reconciliation")
        try:
            actual = _money(usage.get("cost"))
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            details = usage.get("completion_tokens_details")
            reasoning_tokens = details.get("reasoning_tokens") if isinstance(details, Mapping) else None
        except OpenRouterBudgetError:
            self.mark_unknown(reservation_id, reason="usage_cost_missing_or_invalid")
            raise OpenRouterBudgetError(
                "OpenRouter cost is unavailable; budget held for reconciliation"
            ) from None
        for token_count in (prompt_tokens, completion_tokens, reasoning_tokens):
            if token_count is not None and (type(token_count) is not int or token_count < 0):
                self.mark_unknown(reservation_id, reason="usage_token_count_invalid")
                raise OpenRouterBudgetError(
                    "OpenRouter token usage is invalid; budget held for reconciliation"
                )

        now = time.time()
        overrun = False
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            reservation = connection.execute(
                "SELECT status,estimate_usd FROM openrouter_budget_reservations WHERE id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation[0] != "RESERVED":
                connection.rollback()
                raise OpenRouterBudgetError("OpenRouter reservation is not settleable")
            estimate = _money(reservation[1])
            state = self._state(connection)
            spent, reserved = _money(state[1]), _money(state[2])
            overrun = actual > estimate or spent + reserved - estimate + actual > self.budget_usd
            connection.execute(
                "UPDATE openrouter_budget_reservations SET status='SETTLED',actual_usd=?, "
                "response_provider=?,prompt_tokens=?,completion_tokens=?,reasoning_tokens=?,updated_at=? WHERE id=?",
                (
                    str(actual),
                    provider,
                    prompt_tokens,
                    completion_tokens,
                    reasoning_tokens,
                    now,
                    reservation_id,
                ),
            )
            connection.execute(
                "UPDATE openrouter_budget_state SET spent_usd=?,reserved_usd=?,halted=?,halt_reason=?,updated_at=? WHERE singleton=1",
                (
                    str(spent + actual),
                    str(max(Decimal(0), reserved - estimate)),
                    int(bool(state[3]) or overrun),
                    state[5]
                    if state[3]
                    else ("provider_cost_exceeded_reservation_or_cap" if overrun else None),
                    now,
                ),
            )
            connection.commit()
        if overrun:
            logger.error("openrouter_budget_overrun usage_recorded=true")
            raise OpenRouterBudgetError("OpenRouter reported cost exceeded the reserved maximum; budget is halted")

    @staticmethod
    def _state(connection: sqlite3.Connection) -> tuple:
        row = connection.execute(
            "SELECT budget_usd,spent_usd,reserved_usd,halted,alert_level,halt_reason "
            "FROM openrouter_budget_state WHERE singleton=1"
        ).fetchone()
        if row is None:
            raise OpenRouterBudgetError("OpenRouter budget state is unavailable")
        return row

    def snapshot(self) -> dict[str, object]:
        with self._connection() as connection:
            state = self._state(connection)
            counts = dict(
                connection.execute(
                    "SELECT status,count(*) FROM openrouter_budget_reservations GROUP BY status"
                ).fetchall()
            )
        limit, spent, reserved = _money(state[0]), _money(state[1]), _money(state[2])
        return {
            "budget_usd": str(limit),
            "spent_usd": str(spent),
            "reserved_usd": str(reserved),
            "remaining_usd": str(max(Decimal(0), limit - spent - reserved)),
            "max_concurrent_requests": self.max_concurrent_requests,
            "max_requests_per_minute": self.max_requests_per_minute,
            "halted": bool(state[3]),
            "reservation_counts": counts,
        }


def create_openrouter_budget(settings) -> OpenRouterBudget | None:
    if (
        settings.llama_mode != "openai_compatible"
        or settings.llm_api_base is None
        or settings.llm_api_base.host != "openrouter.ai"
    ):
        return None
    if (
        settings.ai_index_root is None
        or settings.llm_openrouter_max_prompt_price is None
        or settings.llm_openrouter_max_completion_price is None
    ):
        raise OpenRouterBudgetError("OpenRouter requires persistent budget storage and explicit price limits")
    database_path = settings.ai_openrouter_budget_path or (
        settings.ai_index_root / ".openrouter-budget.sqlite3"
    )
    return OpenRouterBudget(
        database_path,
        budget_usd=settings.ai_openrouter_budget_usd,
        prompt_price_per_million=settings.llm_openrouter_max_prompt_price,
        completion_price_per_million=settings.llm_openrouter_max_completion_price,
        max_concurrent_requests=settings.ai_openrouter_max_concurrent_requests,
        max_requests_per_minute=settings.ai_openrouter_max_requests_per_minute,
    )


def main() -> int:
    from app.config import Settings

    try:
        budget = create_openrouter_budget(Settings())
    except (OSError, ValueError):
        print('{"status":"unavailable"}')
        return 1
    if budget is None:
        print('{"status":"disabled"}')
        return 1
    print(json.dumps({"status": "ready", **budget.snapshot()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
