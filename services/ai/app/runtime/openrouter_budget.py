"""Durable local spend reservations for OpenRouter inference attempts."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from collections.abc import Mapping
from contextlib import contextmanager
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

logger = logging.getLogger("app.openrouter_budget")
_USD_PER_MILLION = Decimal(1_000_000)
_STALE_RESERVATION_SECONDS = 900


class OpenRouterBudgetError(ValueError):
    """A paid OpenRouter request must not proceed or its cost needs reconciliation."""


class _PostgresCursor:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows


class _PostgresBudgetConnection:
    """DB-API-shaped view over the AI-owned SQLAlchemy connection."""

    _LOCK_ID = 8_437_221_701
    _TABLES: ClassVar[dict[str, str]] = {
        "openrouter_budget_state": "external_ai_budget_state",
        "openrouter_budget_reservations": "external_ai_budget_reservations",
    }
    _COLUMNS: ClassVar[dict[str, tuple[str, ...]]] = {
        "openrouter_budget_state": (
            "singleton", "budget_usd", "max_concurrent_requests", "max_requests_per_minute",
            "provider_quota_verified", "billing_safety_confirmed", "provider_rpm_limit",
            "provider_tpm_limit", "spent_usd", "reserved_usd", "halted", "halt_reason",
            "alert_level", "updated_at",
        ),
        "openrouter_budget_reservations": (
            "id", "status", "estimate_usd", "actual_usd", "model", "provider",
            "billing_unit", "billable_units", "unit_price_usd",
            "response_provider", "prompt_tokens", "completion_tokens", "reasoning_tokens",
            "http_status", "reason", "reconciled_by", "reconciliation_note", "reconciled_at",
            "created_at", "updated_at",
        ),
    }

    def __init__(self, connection):
        self._connection = connection

    def executescript(self, _script: str) -> None:
        # The PostgreSQL versioned schema is owned by Alembic, never created at runtime.
        return None

    def execute(self, statement: str, parameters=()):
        from sqlalchemy import text
        from sqlalchemy.exc import SQLAlchemyError

        match = re.fullmatch(r"PRAGMA table_info\((\w+)\)", statement.strip(), re.IGNORECASE)
        if match:
            columns = self._COLUMNS.get(match.group(1))
            if columns is None:
                raise sqlite3.OperationalError("Unknown AI budget table")
            return _PostgresCursor((index, name) for index, name in enumerate(columns))
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            try:
                self._connection.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"),
                    {"lock_id": self._LOCK_ID},
                )
            except SQLAlchemyError as exc:
                raise sqlite3.OperationalError("AI budget transaction is unavailable") from exc
            return _PostgresCursor()

        for legacy_table, postgres_table in self._TABLES.items():
            statement = re.sub(
                rf"(?<![\w.]){legacy_table}(?!\w)", f"ai.{postgres_table}", statement
            )
        values = tuple(parameters or ())
        bindings = {}

        def bind(_match):
            key = f"p{len(bindings)}"
            try:
                bindings[key] = values[len(bindings)]
            except IndexError as exc:
                raise sqlite3.ProgrammingError("AI budget bind parameter count mismatch") from exc
            return f":{key}"

        try:
            sql = re.sub(r"\?", bind, statement)
            if len(bindings) != len(values):
                raise sqlite3.ProgrammingError("AI budget bind parameter count mismatch")
            return self._connection.execute(text(sql), bindings)
        except SQLAlchemyError as exc:
            raise sqlite3.OperationalError("AI budget transaction is unavailable") from exc

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()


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


def _price_ceiling(value: object) -> Decimal:
    _money(value)  # Validate before using the exact configured price.
    return Decimal(str(value)).quantize(Decimal("0.000000000001"), rounding=ROUND_CEILING)


class OpenRouterBudget:
    """Cross-process budget gate shared by API and worker via their named AI volume."""

    def __init__(
        self,
        database_path: Path | None,
        *,
        budget_usd: Decimal,
        prompt_price_per_million: Decimal,
        completion_price_per_million: Decimal,
        max_concurrent_requests: int = 1,
        max_requests_per_minute: int = 60,
        provider_quota_verified: bool = False,
        local_rate_limits_enforced: bool = False,
        provider_rpm_limit: int | None = None,
        provider_tpm_limit: int | None = None,
        billing_safety_confirmed: bool = False,
        reconcile_limits: bool = False,
    ) -> None:
        self.database_path = Path(database_path) if database_path is not None else None
        self.budget_usd = _money(budget_usd)
        self.prompt_price = _price_ceiling(prompt_price_per_million)
        self.completion_price = _price_ceiling(completion_price_per_million)
        self.max_concurrent_requests = max_concurrent_requests
        self.max_requests_per_minute = max_requests_per_minute
        self.provider_quota_verified = provider_quota_verified
        self.local_rate_limits_enforced = local_rate_limits_enforced
        self.provider_rpm_limit = provider_rpm_limit
        self.provider_tpm_limit = provider_tpm_limit
        self.billing_safety_confirmed = billing_safety_confirmed
        self.reconcile_limits = reconcile_limits
        if self.budget_usd <= 0 or self.prompt_price <= 0 or self.completion_price <= 0:
            raise OpenRouterBudgetError("OpenRouter budget and prices must be positive")
        if type(max_concurrent_requests) is not int or not 1 <= max_concurrent_requests <= 8:
            raise OpenRouterBudgetError("OpenRouter concurrency cap must be between 1 and 8")
        if type(max_requests_per_minute) is not int or not 1 <= max_requests_per_minute <= 60:
            raise OpenRouterBudgetError("OpenRouter requests-per-minute cap must be between 1 and 60")
        if type(provider_quota_verified) is not bool:
            raise OpenRouterBudgetError("OpenRouter provider quota verification must be explicit")
        if type(local_rate_limits_enforced) is not bool:
            raise OpenRouterBudgetError("OpenRouter local rate-limit enforcement must be explicit")
        if type(billing_safety_confirmed) is not bool:
            raise OpenRouterBudgetError("OpenRouter billing safety confirmation must be explicit")
        if (provider_quota_verified or local_rate_limits_enforced) and (
            type(provider_rpm_limit) is not int
            or provider_rpm_limit < max_requests_per_minute
            or type(provider_tpm_limit) is not int
            or provider_tpm_limit < 1
        ):
            raise OpenRouterBudgetError("Verified OpenRouter provider RPM/TPM limits are invalid")
        if self.database_path is not None:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    @contextmanager
    def _connection(self):
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            yield connection
        except sqlite3.Error:
            raise OpenRouterBudgetError("OpenRouter budget ledger is unavailable; inference is blocked") from None
        finally:
            if connection is not None:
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
                    provider_quota_verified INTEGER NOT NULL DEFAULT 0,
                    billing_safety_confirmed INTEGER NOT NULL DEFAULT 0,
                    provider_rpm_limit INTEGER,
                    provider_tpm_limit INTEGER,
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
                    billing_unit TEXT NOT NULL DEFAULT 'token',
                    billable_units TEXT NOT NULL DEFAULT '0',
                    unit_price_usd TEXT,
                    response_provider TEXT,
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    reasoning_tokens INTEGER,
                    http_status INTEGER,
                    reason TEXT,
                    reconciled_by TEXT,
                    reconciliation_note TEXT,
                    reconciled_at REAL,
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
            if "provider_quota_verified" not in state_columns:
                connection.execute(
                    "ALTER TABLE openrouter_budget_state "
                    "ADD COLUMN provider_quota_verified INTEGER NOT NULL DEFAULT 0"
                )
            if "billing_safety_confirmed" not in state_columns:
                connection.execute(
                    "ALTER TABLE openrouter_budget_state "
                    "ADD COLUMN billing_safety_confirmed INTEGER NOT NULL DEFAULT 0"
                )
            if "provider_rpm_limit" not in state_columns:
                connection.execute(
                    "ALTER TABLE openrouter_budget_state ADD COLUMN provider_rpm_limit INTEGER"
                )
            if "provider_tpm_limit" not in state_columns:
                connection.execute(
                    "ALTER TABLE openrouter_budget_state ADD COLUMN provider_tpm_limit INTEGER"
                )
            reservation_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(openrouter_budget_reservations)")
            }
            for column, definition in (
                ("reconciled_by", "TEXT"),
                ("reconciliation_note", "TEXT"),
                ("reconciled_at", "REAL"),
                ("billing_unit", "TEXT NOT NULL DEFAULT 'token'"),
                ("billable_units", "TEXT NOT NULL DEFAULT '0'"),
                ("unit_price_usd", "TEXT"),
            ):
                if column not in reservation_columns:
                    connection.execute(
                        f"ALTER TABLE openrouter_budget_reservations ADD COLUMN {column} {definition}"
                    )
            connection.commit()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT budget_usd,max_concurrent_requests,max_requests_per_minute,"
                "provider_quota_verified,billing_safety_confirmed,provider_rpm_limit,provider_tpm_limit,halted "
                "FROM openrouter_budget_state WHERE singleton=1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO openrouter_budget_state "
                    "(singleton,budget_usd,max_concurrent_requests,max_requests_per_minute,"
                    "provider_quota_verified,billing_safety_confirmed,provider_rpm_limit,provider_tpm_limit,"
                    "spent_usd,reserved_usd,updated_at) VALUES (1,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(self.budget_usd),
                        self.max_concurrent_requests,
                        self.max_requests_per_minute,
                        int(self.provider_quota_verified),
                        int(self.billing_safety_confirmed),
                        self.provider_rpm_limit,
                        self.provider_tpm_limit,
                        "0",
                        "0",
                        time.time(),
                    ),
                )
            elif _money(row[0]) != self.budget_usd:
                connection.rollback()
                raise OpenRouterBudgetError(
                    "The global OpenRouter budget cap cannot be changed during reconciliation"
                )
            elif row[1:7] != (
                self.max_concurrent_requests,
                self.max_requests_per_minute,
                int(self.provider_quota_verified),
                int(self.billing_safety_confirmed),
                self.provider_rpm_limit,
                self.provider_tpm_limit,
            ):
                if not self.reconcile_limits:
                    connection.rollback()
                    raise OpenRouterBudgetError(
                        "Persisted OpenRouter request limits differ from configuration; operator reconciliation required"
                    )
                unresolved = connection.execute(
                    "SELECT count(*) FROM openrouter_budget_reservations "
                    "WHERE status IN ('RESERVED','UNKNOWN')"
                ).fetchone()[0]
                if row[7] or unresolved:
                    connection.rollback()
                    raise OpenRouterBudgetError(
                        "OpenRouter request limits cannot change while usage requires reconciliation"
                    )
                connection.execute(
                    "UPDATE openrouter_budget_state SET max_concurrent_requests=?, "
                    "max_requests_per_minute=?,provider_quota_verified=?,billing_safety_confirmed=?,provider_rpm_limit=?,"
                    "provider_tpm_limit=?,updated_at=? WHERE singleton=1",
                    (
                        self.max_concurrent_requests,
                        self.max_requests_per_minute,
                        int(self.provider_quota_verified),
                        int(self.billing_safety_confirmed),
                        self.provider_rpm_limit,
                        self.provider_tpm_limit,
                        time.time(),
                    ),
                )
            connection.commit()
        if self.database_path is not None and os.name == "posix":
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
        prompt_price_per_million: Decimal | str | float | None = None,
        completion_price_per_million: Decimal | str | float | None = None,
        billing_unit: str = "token",
        billable_units: Decimal | int | None = None,
        price_per_unit_usd: Decimal | str | float | None = None,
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
        if not isinstance(billing_unit, str) or billing_unit not in {"token", "page", "image", "request"}:
            raise OpenRouterBudgetError("External AI billing unit is invalid")
        if not self.billing_safety_confirmed:
            raise OpenRouterBudgetError("OpenRouter billing safety is unverified; inference is blocked")
        if not (self.provider_quota_verified or self.local_rate_limits_enforced):
            raise OpenRouterBudgetError(
                "Verified provider quota or approved local rate limits are required before inference"
            )
        if self.provider_rpm_limit is None or self.provider_tpm_limit is None:
            raise OpenRouterBudgetError("Explicit provider or local RPM/TPM limits are required")
        if self.max_requests_per_minute > self.provider_rpm_limit:
            raise OpenRouterBudgetError("Local OpenRouter RPM exceeds the verified provider RPM")
        if (max_prompt_tokens + max_completion_tokens) * self.max_requests_per_minute > self.provider_tpm_limit:
            raise OpenRouterBudgetError("Local maximum token rate exceeds the verified provider TPM")
        if billing_unit == "token":
            if price_per_unit_usd is not None:
                raise OpenRouterBudgetError("Token billing uses per-million-token prices")
            units = Decimal(max_prompt_tokens + max_completion_tokens)
            if billable_units is not None:
                try:
                    declared_units = Decimal(str(billable_units))
                except InvalidOperation:
                    raise OpenRouterBudgetError("Token billable units are invalid") from None
                if not declared_units.is_finite() or declared_units != units:
                    raise OpenRouterBudgetError("Token billable units must match the reserved token ceiling")
            prompt_price = self.prompt_price if prompt_price_per_million is None else _price_ceiling(
                prompt_price_per_million
            )
            completion_price = self.completion_price if completion_price_per_million is None else _price_ceiling(
                completion_price_per_million
            )
            unit_price = None
            estimate = (
                Decimal(max_prompt_tokens) * prompt_price
                + Decimal(max_completion_tokens) * completion_price
            ) / _USD_PER_MILLION
        else:
            allowed_units = {"page", "image", "request"}
            if billing_unit not in allowed_units or price_per_unit_usd is None or billable_units is None:
                raise OpenRouterBudgetError("Non-token billing requires an explicit unit, quantity and maximum unit price")
            try:
                units = Decimal(str(billable_units))
                unit_price = _price_ceiling(price_per_unit_usd)
            except (InvalidOperation, ValueError):
                raise OpenRouterBudgetError("Non-token billable units or price are invalid") from None
            if not units.is_finite() or units <= 0 or units > 1_000_000:
                raise OpenRouterBudgetError("Non-token billable units are outside the supported range")
            estimate = units * unit_price
        # Round up to the ledger precision so a billable request cannot reserve zero.
        estimate = estimate.quantize(Decimal("0.000000000001"), rounding=ROUND_CEILING)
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
                "(id,status,estimate_usd,model,provider,billing_unit,billable_units,unit_price_usd,created_at,updated_at) "
                "VALUES (?,'RESERVED',?,?,?,?,?,?,?,?)",
                (
                    reservation_id, str(estimate), model, provider, billing_unit,
                    str(units), str(unit_price) if unit_price is not None else None, now, now,
                ),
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
        if status_code not in {400, 401, 402, 403, 404, 422}:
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

    def reconcile_unknown(
        self,
        reservation_id: str,
        *,
        operator_reference: str,
        actual_cost: Decimal | str | float | None = None,
        provider: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        confirmed_no_charge: bool = False,
    ) -> None:
        """Resolve UNKNOWN only from explicit operator-verified provider evidence."""
        if (
            not operator_reference
            or len(operator_reference) > 120
            or any(character in operator_reference for character in "\r\n")
        ):
            raise OpenRouterBudgetError("An operator reference of at most 120 characters is required")
        if type(confirmed_no_charge) is not bool:
            raise OpenRouterBudgetError("No-charge confirmation must be explicit")
        if confirmed_no_charge == (actual_cost is not None):
            raise OpenRouterBudgetError("Provide actual cost or explicit no-charge confirmation, exclusively")
        if not confirmed_no_charge and (
            not isinstance(provider, str)
            or not provider
            or any(type(value) is not int or value < 0 for value in (prompt_tokens, completion_tokens))
            or (reasoning_tokens is not None and (type(reasoning_tokens) is not int or reasoning_tokens < 0))
        ):
            raise OpenRouterBudgetError("Verified usage requires provider and valid token counts")

        actual = Decimal(0) if confirmed_no_charge else _money(actual_cost)
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            reservation = connection.execute(
                "SELECT status,estimate_usd FROM openrouter_budget_reservations WHERE id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation[0] != "UNKNOWN":
                connection.rollback()
                raise OpenRouterBudgetError("Only an UNKNOWN reservation can be reconciled")
            estimate = _money(reservation[1])
            state = self._state(connection)
            spent, reserved = _money(state[1]), _money(state[2])
            overrun = actual > estimate or spent + reserved - estimate + actual > self.budget_usd
            status = "REJECTED" if confirmed_no_charge else "SETTLED"
            connection.execute(
                "UPDATE openrouter_budget_reservations SET status=?,actual_usd=?,response_provider=?,"
                "prompt_tokens=?,completion_tokens=?,reasoning_tokens=?,reconciled_by=?,"
                "reconciliation_note=?,reconciled_at=?,updated_at=? WHERE id=?",
                (
                    status,
                    str(actual),
                    provider,
                    prompt_tokens,
                    completion_tokens,
                    reasoning_tokens,
                    operator_reference,
                    "operator_confirmed_no_charge" if confirmed_no_charge else "operator_verified_usage",
                    now,
                    now,
                    reservation_id,
                ),
            )
            unresolved = connection.execute(
                "SELECT count(*) FROM openrouter_budget_reservations WHERE status IN ('RESERVED','UNKNOWN')"
            ).fetchone()[0]
            held_for_unknown = bool(state[3]) and state[5] != "provider_cost_exceeded_reservation_or_cap"
            halted = bool(overrun or (held_for_unknown and unresolved))
            halt_reason = (
                "provider_cost_exceeded_reservation_or_cap"
                if overrun
                else state[5] if halted else None
            )
            connection.execute(
                "UPDATE openrouter_budget_state SET spent_usd=?,reserved_usd=?,halted=?,halt_reason=?,updated_at=? "
                "WHERE singleton=1",
                (
                    str(spent + actual),
                    str(max(Decimal(0), reserved - estimate)),
                    int(halted),
                    halt_reason,
                    now,
                ),
            )
            connection.commit()
        if overrun:
            logger.error("openrouter_budget_reconciliation_overrun usage_recorded=true")
            raise OpenRouterBudgetError("Reconciled provider cost exceeded reservation; budget remains halted")

    def reconcile_settled_cost(
        self,
        reservation_id: str,
        *,
        operator_reference: str,
        actual_cost: Decimal | str | float,
        provider: str,
        prompt_tokens: int,
        completion_tokens: int,
        reasoning_tokens: int | None = None,
    ) -> None:
        """Correct a SETTLED amount when provider generation evidence supersedes estimates."""
        if (
            not operator_reference
            or len(operator_reference) > 120
            or any(character in operator_reference for character in "\r\n")
            or not isinstance(provider, str)
            or not provider
            or any(type(value) is not int or value < 0 for value in (prompt_tokens, completion_tokens))
            or (reasoning_tokens is not None and (type(reasoning_tokens) is not int or reasoning_tokens < 0))
        ):
            raise OpenRouterBudgetError("Provider cost reconciliation evidence is invalid")
        actual = _money(actual_cost)
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            reservation = connection.execute(
                "SELECT status,estimate_usd,actual_usd FROM openrouter_budget_reservations WHERE id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation[0] != "SETTLED" or reservation[2] is None:
                connection.rollback()
                raise OpenRouterBudgetError("Only a SETTLED reservation can be corrected from provider evidence")
            previous = _money(reservation[2])
            estimate = _money(reservation[1])
            state = self._state(connection)
            spent, reserved = _money(state[1]), _money(state[2])
            corrected_spend = spent - previous + actual
            overrun = actual > estimate or corrected_spend + reserved > self.budget_usd
            halt_reason = "provider_cost_exceeded_reservation_or_cap" if overrun else state[5]
            connection.execute(
                "UPDATE openrouter_budget_reservations SET actual_usd=?,response_provider=?,prompt_tokens=?,"
                "completion_tokens=?,reasoning_tokens=?,reconciled_by=?,reconciliation_note=?,reconciled_at=?,updated_at=? "
                "WHERE id=?",
                (
                    str(actual), provider, prompt_tokens, completion_tokens, reasoning_tokens,
                    operator_reference, "provider_verified_settled_cost_adjustment", now, now, reservation_id,
                ),
            )
            connection.execute(
                "UPDATE openrouter_budget_state SET spent_usd=?,halted=?,halt_reason=?,updated_at=? WHERE singleton=1",
                (str(corrected_spend), int(bool(state[3]) or overrun), halt_reason, now),
            )
            connection.commit()
        if overrun:
            logger.error("openrouter_budget_settled_cost_overrun usage_recorded=true")
            raise OpenRouterBudgetError("Provider-verified settled cost exceeded reservation or cap; budget halted")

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
            "provider_quota_verified": self.provider_quota_verified,
            "local_rate_limits_enforced": self.local_rate_limits_enforced,
            "billing_safety_confirmed": self.billing_safety_confirmed,
            "provider_rpm_limit": self.provider_rpm_limit,
            "provider_tpm_limit": self.provider_tpm_limit,
            "halted": bool(state[3]),
            "reservation_counts": counts,
        }


class PostgresOpenRouterBudget(OpenRouterBudget):
    """PostgreSQL-backed ledger shared by Cloud Run API and worker instances."""

    def __init__(self, engine, **kwargs):
        self._engine = engine
        super().__init__(None, **kwargs)

    def _connect(self):
        from sqlalchemy.exc import SQLAlchemyError

        try:
            return _PostgresBudgetConnection(self._engine.connect())
        except SQLAlchemyError as exc:
            raise sqlite3.OperationalError("AI budget database is unavailable") from exc


def create_openrouter_budget(
    settings, *, database=None, reconcile_limits: bool = False
) -> OpenRouterBudget | None:
    if (
        settings.llama_mode != "openai_compatible"
        or settings.llm_api_base is None
    ):
        if not (
            settings.ai_embedding_backend == "external"
            or settings.ai_reranker_backend == "external"
            or settings.ai_ocr_backend == "external"
        ):
            return None
        budget_values = {
            "budget_usd": settings.ai_openrouter_budget_usd,
            "prompt_price_per_million": Decimal("0.075"),
            "completion_price_per_million": Decimal("0.20"),
            "max_concurrent_requests": settings.ai_openrouter_max_concurrent_requests,
            "max_requests_per_minute": settings.ai_openrouter_max_requests_per_minute,
            "provider_quota_verified": settings.ai_openrouter_provider_quota_verified,
            "local_rate_limits_enforced": settings.ai_openrouter_local_rate_limits_enforced,
            "provider_rpm_limit": settings.ai_openrouter_provider_rpm_limit,
            "provider_tpm_limit": settings.ai_openrouter_provider_tpm_limit,
            "billing_safety_confirmed": settings.ai_openrouter_billing_safety_confirmed,
            "reconcile_limits": reconcile_limits,
        }
        if settings.ai_budget_ledger_backend == "postgres":
            if database is None:
                raise OpenRouterBudgetError("PostgreSQL AI budget database is unavailable")
            database.ping()
            return PostgresOpenRouterBudget(database.engine, **budget_values)
        if settings.lumi_environment != "local_dev":
            raise OpenRouterBudgetError("Non-local external AI requires the PostgreSQL budget ledger")
        if settings.ai_index_root is None:
            raise OpenRouterBudgetError("SQLite external AI ledger requires persistent local storage")
        return OpenRouterBudget(settings.ai_index_root / ".external-ai-budget.sqlite3", **budget_values)
    if not settings.ai_external_provider_approved:
        raise OpenRouterBudgetError("External AI provider has not been approved")
    is_openrouter = settings.llm_api_base.host == "openrouter.ai"
    if is_openrouter:
        if (
            settings.llm_openrouter_provider is None
            or settings.llm_openrouter_max_prompt_price is None
            or settings.llm_openrouter_max_completion_price is None
        ):
            raise OpenRouterBudgetError("OpenRouter requires an explicit provider and price ceilings")
        prompt_price = settings.llm_openrouter_max_prompt_price
        completion_price = settings.llm_openrouter_max_completion_price
        budget_usd = settings.ai_openrouter_budget_usd
        max_concurrent = settings.ai_openrouter_max_concurrent_requests
        max_rpm = settings.ai_openrouter_max_requests_per_minute
        quota_verified = settings.ai_openrouter_provider_quota_verified
        provider_rpm = settings.ai_openrouter_provider_rpm_limit
        provider_tpm = settings.ai_openrouter_provider_tpm_limit
        billing_confirmed = settings.ai_openrouter_billing_safety_confirmed
        database_path = settings.ai_openrouter_budget_path or (
            settings.ai_index_root / ".openrouter-budget.sqlite3"
            if settings.ai_index_root is not None
            else None
        )
    else:
        if (
            settings.ai_external_provider_name is None
            or settings.ai_external_max_prompt_price_per_million is None
            or settings.ai_external_max_completion_price_per_million is None
        ):
            raise OpenRouterBudgetError("External AI provider and price ceilings are required")
        prompt_price = settings.ai_external_max_prompt_price_per_million
        completion_price = settings.ai_external_max_completion_price_per_million
        budget_usd = settings.ai_external_budget_usd
        max_concurrent = settings.ai_external_max_concurrent_requests
        max_rpm = settings.ai_external_max_requests_per_minute
        quota_verified = settings.ai_external_provider_quota_verified
        provider_rpm = settings.ai_external_provider_rpm_limit
        provider_tpm = settings.ai_external_provider_tpm_limit
        billing_confirmed = settings.ai_external_billing_safety_confirmed
        database_path = (
            settings.ai_index_root / ".external-ai-budget.sqlite3"
            if settings.ai_index_root is not None
            else None
        )
    if settings.ai_budget_ledger_backend == "sqlite" and database_path is None:
        raise OpenRouterBudgetError("SQLite external AI ledger requires persistent local storage")
    budget_values = {
        "budget_usd": budget_usd,
        "prompt_price_per_million": prompt_price,
        "completion_price_per_million": completion_price,
        "max_concurrent_requests": max_concurrent,
        "max_requests_per_minute": max_rpm,
        "provider_quota_verified": quota_verified,
        "local_rate_limits_enforced": (
            settings.ai_openrouter_local_rate_limits_enforced if is_openrouter else False
        ),
        "provider_rpm_limit": provider_rpm,
        "provider_tpm_limit": provider_tpm,
        "billing_safety_confirmed": billing_confirmed,
        "reconcile_limits": reconcile_limits,
    }
    if settings.ai_budget_ledger_backend == "postgres":
        if database is None:
            raise OpenRouterBudgetError("PostgreSQL AI budget database is unavailable")
        database.ping()
        return PostgresOpenRouterBudget(database.engine, **budget_values)
    if settings.lumi_environment == "production":
        raise OpenRouterBudgetError("Production external AI requires the PostgreSQL budget ledger")
    return OpenRouterBudget(database_path, **budget_values)


# Keep the original import names for local compatibility while Cloud Run uses
# the provider-neutral ledger contract and PostgreSQL backend.
ExternalAIBudget = OpenRouterBudget
ExternalAIBudgetError = OpenRouterBudgetError
PostgresExternalAIBudget = PostgresOpenRouterBudget
create_external_ai_budget = create_openrouter_budget


def main(argv: list[str] | None = None) -> int:
    import argparse

    from sqlalchemy.exc import SQLAlchemyError

    from app.config import Settings

    parser = argparse.ArgumentParser(description="Inspect the durable OpenRouter cost ledger")
    parser.add_argument(
        "--reconcile-limits",
        action="store_true",
        help="apply configured concurrency/RPM limits after verified quota acceptance",
    )
    parser.add_argument("--reconcile-reservation", help="operator-reconcile one UNKNOWN reservation")
    resolution = parser.add_mutually_exclusive_group()
    resolution.add_argument("--actual-cost", help="provider-confirmed actual USD cost")
    resolution.add_argument("--confirm-no-charge", action="store_true")
    parser.add_argument("--provider", help="provider name from verified usage evidence")
    parser.add_argument("--prompt-tokens", type=int)
    parser.add_argument("--completion-tokens", type=int)
    parser.add_argument("--reasoning-tokens", type=int)
    parser.add_argument("--operator-reference", help="ticket or provider activity reference")
    arguments = parser.parse_args(argv)
    provider_quota_verified = os.getenv("TESTING_AI_PROVIDER_QUOTA_VERIFIED") == "true"
    local_limits_approved = os.getenv("TESTING_AI_LOCAL_RATE_LIMITS_APPROVED") == "true"
    if arguments.reconcile_limits and (
        os.getenv("TESTING_AI_PROFILE") != "bounded-real"
        or not (provider_quota_verified or local_limits_approved)
        or os.getenv("TESTING_AI_BILLING_SAFETY_CONFIRMED") != "true"
    ):
        print('{"status":"blocked","reason":"bounded-real quota and billing-safety confirmation required"}')
        return 2
    database = None
    try:
        settings = Settings()
        if (
            arguments.reconcile_limits
            and local_limits_approved
            and not provider_quota_verified
            and not settings.ai_openrouter_local_rate_limits_enforced
        ):
            print('{"status":"blocked","reason":"explicit local AI rate limits are not enforced"}')
            return 2
        if settings.ai_budget_ledger_backend == "postgres":
            from app.common.db import Database

            database = Database(settings)
            database.ping()
        budget = create_openrouter_budget(
            settings,
            database=database,
            reconcile_limits=arguments.reconcile_limits,
        )
    except (OSError, ValueError, SQLAlchemyError):
        if database is not None:
            database.close()
        print('{"status":"unavailable"}')
        return 1
    if budget is None:
        if database is not None:
            database.close()
        print('{"status":"disabled"}')
        return 1
    try:
        if arguments.reconcile_reservation:
            if arguments.operator_reference is None or (
                arguments.actual_cost is None and not arguments.confirm_no_charge
            ):
                print('{"status":"blocked","reason":"operator reference and verified usage or no-charge confirmation required"}')
                return 2
            try:
                budget.reconcile_unknown(
                    arguments.reconcile_reservation,
                    operator_reference=arguments.operator_reference,
                    actual_cost=arguments.actual_cost,
                    provider=arguments.provider,
                    prompt_tokens=arguments.prompt_tokens,
                    completion_tokens=arguments.completion_tokens,
                    reasoning_tokens=arguments.reasoning_tokens,
                    confirmed_no_charge=arguments.confirm_no_charge,
                )
            except ValueError:
                print('{"status":"blocked","reason":"reservation reconciliation failed"}')
                return 2
            print(json.dumps({"status": "reconciled", **budget.snapshot()}, sort_keys=True))
            return 0
        print(json.dumps({"status": "ready", **budget.snapshot()}, sort_keys=True))
        return 0
    finally:
        if database is not None:
            database.close()


if __name__ == "__main__":
    raise SystemExit(main())
