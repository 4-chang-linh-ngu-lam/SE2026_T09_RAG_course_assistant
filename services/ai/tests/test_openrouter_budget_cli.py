from types import SimpleNamespace

from sqlalchemy.exc import SQLAlchemyError

from app import config
from app.common import db
from app.runtime import openrouter_budget


class _Budget:
    def __init__(self):
        self.reconcile_limits = None

    def snapshot(self):
        return {"budget_usd": "2.500000000000", "reserved_usd": "0.000000000000"}


class _Database:
    instance = None

    def __init__(self, settings):
        self.settings = settings
        self.pinged = False
        self.closed = False
        type(self).instance = self

    def ping(self):
        self.pinged = True

    def close(self):
        self.closed = True


def test_postgres_budget_cli_uses_database_for_limit_reconciliation(monkeypatch, capsys):
    settings = SimpleNamespace(ai_budget_ledger_backend="postgres")
    budget = _Budget()
    monkeypatch.setattr(config, "Settings", lambda: settings)
    monkeypatch.setattr(db, "Database", _Database)
    monkeypatch.setattr(
        openrouter_budget,
        "create_openrouter_budget",
        lambda received_settings, *, database, reconcile_limits: (
            setattr(budget, "reconcile_limits", reconcile_limits) or budget
        ),
    )
    monkeypatch.setenv("TESTING_AI_PROFILE", "bounded-real")
    monkeypatch.setenv("TESTING_AI_PROVIDER_QUOTA_VERIFIED", "true")
    monkeypatch.setenv("TESTING_AI_BILLING_SAFETY_CONFIRMED", "true")

    result = openrouter_budget.main(["--reconcile-limits"])

    assert result == 0
    assert _Database.instance.settings is settings
    assert _Database.instance.pinged is True
    assert _Database.instance.closed is True
    assert budget.reconcile_limits is True
    assert '"status": "ready"' in capsys.readouterr().out


def test_postgres_budget_cli_allows_explicitly_approved_local_rate_limits(
    monkeypatch, capsys
):
    settings = SimpleNamespace(
        ai_budget_ledger_backend="postgres",
        ai_openrouter_local_rate_limits_enforced=True,
    )
    budget = _Budget()
    monkeypatch.setattr(config, "Settings", lambda: settings)
    monkeypatch.setattr(db, "Database", _Database)
    monkeypatch.setattr(
        openrouter_budget,
        "create_openrouter_budget",
        lambda received_settings, *, database, reconcile_limits: (
            setattr(budget, "reconcile_limits", reconcile_limits) or budget
        ),
    )
    monkeypatch.setenv("TESTING_AI_PROFILE", "bounded-real")
    monkeypatch.setenv("TESTING_AI_PROVIDER_QUOTA_VERIFIED", "false")
    monkeypatch.setenv("TESTING_AI_LOCAL_RATE_LIMITS_APPROVED", "true")
    monkeypatch.setenv("TESTING_AI_BILLING_SAFETY_CONFIRMED", "true")

    result = openrouter_budget.main(["--reconcile-limits"])

    assert result == 0
    assert budget.reconcile_limits is True
    assert '"status": "ready"' in capsys.readouterr().out


def test_postgres_budget_cli_rejects_local_reconciliation_without_local_guards(
    monkeypatch, capsys
):
    settings = SimpleNamespace(
        ai_budget_ledger_backend="postgres",
        ai_openrouter_local_rate_limits_enforced=False,
    )
    monkeypatch.setattr(config, "Settings", lambda: settings)
    monkeypatch.setenv("TESTING_AI_PROFILE", "bounded-real")
    monkeypatch.setenv("TESTING_AI_PROVIDER_QUOTA_VERIFIED", "false")
    monkeypatch.setenv("TESTING_AI_LOCAL_RATE_LIMITS_APPROVED", "true")
    monkeypatch.setenv("TESTING_AI_BILLING_SAFETY_CONFIRMED", "true")

    result = openrouter_budget.main(["--reconcile-limits"])

    assert result == 2
    assert capsys.readouterr().out.strip() == (
        '{"status":"blocked","reason":"explicit local AI rate limits are not enforced"}'
    )


def test_postgres_budget_cli_fails_closed_when_database_is_unavailable(monkeypatch, capsys):
    settings = SimpleNamespace(ai_budget_ledger_backend="postgres")
    monkeypatch.setattr(config, "Settings", lambda: settings)

    class UnavailableDatabase(_Database):
        def ping(self):
            raise SQLAlchemyError("database unavailable")

    monkeypatch.setattr(db, "Database", UnavailableDatabase)

    result = openrouter_budget.main([])

    assert result == 1
    assert UnavailableDatabase.instance.closed is True
    assert capsys.readouterr().out.strip() == '{"status":"unavailable"}'
