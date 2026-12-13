import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from lumi_service_auth import (
    InvalidServiceJwt,
    ServiceAuthConfig,
    issue_service_jwt,
    verify_service_jwt,
)

from tasks.testing import provision_service_jwt as provision_module
from tasks.testing.provision_service_jwt import (
    CALLS,
    SERVICES,
    _restrict_windows_acl,
    provision,
)


def _env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, value = line.split("=", 1)
        if value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        values[name] = value
    return values


@dataclass(frozen=True)
class ProvisionedEnvironment:
    summary: dict[str, object]
    env: dict[str, str] = field(repr=False)

    def __iter__(self):
        yield self.summary
        yield self.env


@pytest.fixture(scope="module")
def provisioned():
    with tempfile.TemporaryDirectory(prefix="lumi-service-jwt-test-") as temporary:
        summary = provision(Path(temporary) / "runtime")
        yield ProvisionedEnvironment(summary, _env_file(Path(summary["env_file"])))


def _setting(env: dict[str, str], service: str, name: str) -> str:
    prefix = "AI_" if service == "ai" else f"{service.upper()}_"
    return env[f"{prefix}SERVICE_JWT_{name}"]


def test_windows_acl_helper_restricts_credentials_to_current_user(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("USERDOMAIN", "LUMI")
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setattr(provision_module.shutil, "which", lambda name: "icacls.exe")
    monkeypatch.setattr(
        provision_module.subprocess,
        "run",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )

    _restrict_windows_acl(tmp_path / "service.key", "R")

    args, kwargs = calls[0]
    assert args[-1] == "LUMI\\tester:R"
    assert "/inheritance:r" in args
    assert kwargs["check"] is True
    assert kwargs["capture_output"] is True


def _local_trust_json(summary, env: dict[str, str], receiver: str) -> str:
    trust = json.loads(_setting(env, receiver, "TRUSTED_KEYS_JSON"))
    public_dir = Path(summary["public_key_directory"])
    for entry in trust.values():
        entry["public_key_file"] = str(public_dir / Path(entry["public_key_file"]).name)
    return json.dumps(trust)


def test_school_analytics_scope_is_issued_only_to_learning_for_core():
    scope = "core:analytics:school-class-ids:read"
    assert scope in CALLS["learning"]["core"]
    assert all(
        scope not in scopes
        for caller, receivers in CALLS.items()
        for receiver, scopes in receivers.items()
        if caller != "learning"
    )
    assert all(
        scope not in scopes
        for receiver, scopes in CALLS["learning"].items()
        if receiver != "core"
    )


def test_provisioning_creates_distinct_rsa_keys_and_separate_user_secret(provisioned):
    summary, env = provisioned
    public_dir = Path(summary["public_key_directory"])
    private_paths = summary["private_key_files"]
    fingerprints = set()

    for service in SERVICES:
        private_path = Path(private_paths[service])
        private_key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
        public_key = serialization.load_pem_public_key((public_dir / f"{service}.pem").read_bytes())
        assert private_key.key_size >= 2048
        assert private_key.public_key().public_numbers() == public_key.public_numbers()
        if os.name == "posix":
            assert private_path.stat().st_mode & 0o777 == 0o600
        fingerprints.add(private_key.public_key().public_numbers().n)

    assert len(fingerprints) == len(SERVICES)
    assert env["SECRET_KEY"].encode() not in Path(private_paths["core"]).read_bytes()
    assert "INTERNAL_SERVICE_SECRET" not in env
    if os.name == "posix":
        assert Path(summary["env_file"]).stat().st_mode & 0o777 == 0o600


def test_testing_profile_uses_valid_service_modes_and_internal_document_port(provisioned):
    _, env = provisioned
    assert json.loads(env["CORS_ORIGINS"]) == [env["WEB_ORIGIN"]]
    assert env["WEB_ORIGIN"] == "http://localhost:8080"
    assert env["LEARNING_ENVIRONMENT"] == "service"
    assert env["DOCUMENT_API_URL"] == "http://document:8001"
    assert env["DOCUMENT_INTERNAL_URL"] == "http://document:8001"
    assert env["LEARNING_DOCUMENT_API_URL"] == "http://document:8001"
    assert env["LEARNING_API_URL"] == "http://learning:8003"
    assert env["AI_RERANKER_EXTERNAL_PRICE_PER_MILLION"] == "0.02"
    compose = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "compose.testing.yaml").read_text(
            encoding="utf-8"
        )
    )
    full_compose = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "compose.full.yaml").read_text(
            encoding="utf-8"
        )
    )
    reranker_price = full_compose["x-ai"]["environment"][
        "AI_RERANKER_EXTERNAL_PRICE_PER_MILLION"
    ]
    assert reranker_price.endswith(":-0.02}")
    for service in ("ai", "ai-worker"):
        assert compose["services"][service]["environment"]["AI_ENVIRONMENT"] == "service"


@pytest.mark.parametrize(
    ("caller", "receiver", "scope"),
    [
        (caller, receiver, scope)
        for caller, receivers in CALLS.items()
        for receiver, scopes in receivers.items()
        for scope in scopes
    ],
)
def test_issued_tokens_match_receiver_trust_audience_and_scope(
    provisioned, caller: str, receiver: str, scope: str
):
    summary, env = provisioned
    caller_config = ServiceAuthConfig(
        service_identity=caller,
        issuer=_setting(env, caller, "ISSUER"),
        key_id=_setting(env, caller, "KEY_ID"),
        private_key_file=summary["private_key_files"][caller],
        trusted_keys_json="{}",
        expected_audience=caller,
        issued_audiences=tuple(json.loads(_setting(env, caller, "ISSUED_AUDIENCES"))),
        issued_scopes=tuple(json.loads(_setting(env, caller, "ISSUED_SCOPES"))),
    )
    token = issue_service_jwt(caller_config, audience=receiver, scopes={scope})
    receiver_config = ServiceAuthConfig(
        service_identity=receiver,
        issuer=_setting(env, receiver, "ISSUER"),
        key_id=_setting(env, receiver, "KEY_ID"),
        private_key_file=summary["private_key_files"][receiver],
        trusted_keys_json=_local_trust_json(summary, env, receiver),
        expected_audience=receiver,
    )
    principal = verify_service_jwt(
        token, receiver_config, audience=receiver, required_scopes={scope}
    )
    assert principal.service_id == caller
    assert principal.audience == receiver
    assert scope in principal.scopes


def test_receiver_rejects_scope_not_in_its_trust_binding(provisioned):
    summary, env = provisioned
    receiver = "core"
    caller = "document"
    token = issue_service_jwt(
        ServiceAuthConfig(
            service_identity=caller,
            issuer=_setting(env, caller, "ISSUER"),
            key_id=_setting(env, caller, "KEY_ID"),
            private_key_file=summary["private_key_files"][caller],
            trusted_keys_json="{}",
            expected_audience=caller,
            issued_audiences=tuple(json.loads(_setting(env, caller, "ISSUED_AUDIENCES"))),
            issued_scopes=tuple(json.loads(_setting(env, caller, "ISSUED_SCOPES"))),
        ),
        audience=receiver,
        scopes={"ai:ingestion:submit"},
    )
    receiver_config = ServiceAuthConfig(
        service_identity=receiver,
        issuer=_setting(env, receiver, "ISSUER"),
        key_id=_setting(env, receiver, "KEY_ID"),
        private_key_file=summary["private_key_files"][receiver],
        trusted_keys_json=_local_trust_json(summary, env, receiver),
        expected_audience=receiver,
    )
    with pytest.raises(InvalidServiceJwt):
        verify_service_jwt(
            token,
            receiver_config,
            audience=receiver,
            required_scopes={"core:check_access"},
        )


def test_generated_testing_environment_validates_full_compose():
    compose = shutil.which("docker")
    if compose is None:
        pytest.skip("Docker CLI is unavailable; Compose validation requires its parser")
    repo = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="lumi-compose-env-test-") as temporary:
        summary = provision(Path(temporary))
        command = [
            compose,
            "compose",
            "--project-name",
            "lumi-testing",
            "--env-file",
            summary["env_file"],
            "-f",
            str(repo / "compose.yaml"),
            "-f",
            str(repo / "compose.testing.yaml"),
        ]
        for profile in ("document", "learning", "notification", "ai", "gateway", "testing"):
            command.extend(("--profile", profile))
        result = subprocess.run(
            command + ["config", "--format", "json"],
            cwd=repo,
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, "Generated Testing settings must validate the full Compose model"
        model = json.loads(result.stdout)
        services = model["services"]
        assert {"core", "clamav", "document", "learning", "notification", "ai", "db", "web", "gateway"} <= set(services)
        assert services["ai"]["build"]["context"] == str(repo)
        published = [
            (name, port.get("host_ip"))
            for name, service in services.items()
            for port in service.get("ports", [])
        ]
        assert published and all(host_ip == "127.0.0.1" for _, host_ip in published)
        assert not services["ai"].get("ports")
        assert not services["document"].get("ports")
        assert not services["clamav"].get("ports")
        assert any(
            volume.get("source") == "clamav-db"
            and volume.get("target") == "/var/lib/clamav"
            for volume in services["clamav"]["volumes"]
        )
        assert services["document"]["depends_on"]["clamav"]["condition"] == "service_healthy"
        fixture_env = services["core-seed"]["environment"]
        assert fixture_env["CORE_SEED_FIXTURE_TEACHER_COUNT"] == "72"
        assert fixture_env["CORE_SEED_FIXTURE_STUDENT_COUNT"] == "285"
        assert fixture_env["CORE_SEED_FIXTURE_MANIFEST"] == "/run/lumi-testing-fixtures/core-manifest.json"
        assert any(
            volume.get("target") == "/run/lumi-testing-fixtures"
            for volume in services["core-seed"].get("volumes", [])
        )
        fixture_env = services["core-seed"]["environment"]
        assert fixture_env["CORE_SEED_FIXTURE_TEACHER_COUNT"] == "72"
        assert fixture_env["CORE_SEED_FIXTURE_STUDENT_COUNT"] == "285"
        assert fixture_env["CORE_SEED_FIXTURE_MANIFEST"] == "/run/lumi-testing-fixtures/core-manifest.json"
        assert any(
            volume.get("target") == "/run/lumi-testing-fixtures"
            for volume in services["core-seed"].get("volumes", [])
        )


def test_safe_smoke_profile_is_fixed_and_bounded_real_requires_provider_limits(tmp_path):
    summary = provision(tmp_path / "smoke")
    values = _env_file(Path(summary["env_file"]))
    assert values["TESTING_AI_PROFILE"] == "safe-smoke"
    assert values["LLAMA_MODE"] == "disabled"
    assert values["LLM_API_KEY_FILE"] == ""
    assert values["AI_OPENROUTER_MAX_CONCURRENT_REQUESTS"] == "1"
    assert values["AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE"] == "1"
    assert int(values["CORE_SEED_FIXTURE_TEACHER_COUNT"]) + int(
        values["CORE_SEED_FIXTURE_STUDENT_COUNT"]
    ) + 1 == 358
    assert values["CORE_SEED_FIXTURE_MANIFEST"] == "/run/lumi-testing-fixtures/core-manifest.json"

    with pytest.raises(ValueError, match="provider quota confirmation"):
        provision(
            tmp_path / "unconfirmed",
            ai_profile="bounded-real",
            ai_max_concurrent_requests=2,
            ai_max_requests_per_minute=2,
            provider_rpm_limit=3,
            provider_tpm_limit=50_000,
        )

    with pytest.raises(ValueError, match="billing safety"):
        provision(
            tmp_path / "billing-unconfirmed",
            ai_profile="bounded-real",
            ai_max_concurrent_requests=2,
            ai_max_requests_per_minute=2,
            provider_rpm_limit=3,
            provider_tpm_limit=50_000,
            provider_quota_confirmed=True,
        )

    with pytest.raises(ValueError, match="billing safety"):
        provision(
            tmp_path / "billing-unconfirmed",
            ai_profile="bounded-real",
            ai_max_concurrent_requests=2,
            ai_max_requests_per_minute=2,
            provider_rpm_limit=3,
            provider_tpm_limit=50_000,
            provider_quota_confirmed=True,
        )

    summary = provision(
        tmp_path / "bounded",
        ai_profile="bounded-real",
        ai_max_concurrent_requests=2,
        ai_max_requests_per_minute=2,
        provider_rpm_limit=3,
        provider_tpm_limit=50_000,
        provider_quota_confirmed=True,
            billing_safety_confirmed=True,
    )
    values = _env_file(Path(summary["env_file"]))
    assert values["LLAMA_MODE"] == "openai_compatible"
    assert values["LLM_API_KEY_FILE"] == "/run/secrets/openrouter.key"
    assert values["AI_OPENROUTER_MAX_CONCURRENT_REQUESTS"] == "2"
    assert values["AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE"] == "2"
    assert values["AI_LLM_SLOTS"] == "2"
    assert values["TESTING_AI_PROVIDER_QUOTA_VERIFIED"] == "true"
    assert values["TESTING_AI_BILLING_SAFETY_CONFIRMED"] == "true"


def test_cloudrun_provisioning_embeds_public_trust_and_separates_core_user_secret(tmp_path):
    summary = provision(tmp_path / "cloudrun", inline_public_keys=True)
    values = _env_file(Path(summary["env_file"]))
    assert summary["trust_key_mode"] == "inline"
    assert summary["core_user_jwt_secret_file"]
    assert Path(summary["core_user_jwt_secret_file"]).read_text(encoding="ascii") == values["SECRET_KEY"]
    if os.name == "posix":
        assert Path(summary["core_user_jwt_secret_file"]).stat().st_mode & 0o777 == 0o600
    for service in SERVICES:
        prefix = "AI_" if service == "ai" else f"{service.upper()}_"
        trust = json.loads(values[f"{prefix}SERVICE_JWT_TRUSTED_KEYS_JSON"])
        assert trust
        for entry in trust.values():
            assert "public_key_pem" in entry
            assert "public_key_file" not in entry
