import json
from pathlib import Path

import pytest
import yaml

from tasks.testing.cloudrun_gateway_profile import render_gateway_service
from tasks.testing.cloudrun_service_env import validate_service_environment
from tasks.testing.cloudrun_service_profiles import ServiceProfile
from tasks.testing.cloudrun_worker_jobs import WorkerJob
from tasks.testing.provision_service_jwt import SERVICES, provision
from tasks.testing.render_cloudrun_envs import render_environment_files

IMAGE = "asia-southeast1-docker.pkg.dev/project/repo/image@sha256:" + "a" * 64


def _origins_file(tmp_path):
    path = tmp_path / "origins.json"
    path.write_text(json.dumps({service: f"https://lumi-mvp-{service}-abc123.a.run.app" for service in SERVICES}), encoding="utf-8")
    return path


def test_generated_cloudrun_environments_have_inline_public_trust_and_no_secret_payloads(tmp_path):
    generated = provision(tmp_path / "signing", inline_public_keys=True)
    output = tmp_path / "profiles"
    paths = render_environment_files(
        generated_env=Path(generated["env_file"]),
        service_origins=_origins_file(tmp_path),
        web_origin="https://lumi.example.edu",
        region="asia-southeast1",
        document_bucket="lumi-mvp-documents-test",
        ai_bucket="lumi-mvp-ai-artifacts-test",
        clamav_bucket="lumi-mvp-clamav-signatures-test",
        output_dir=output,
    )
    assert len(paths) == 6
    for path in paths:
        values = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert "SECRET_KEY" not in values
        assert not any(key.endswith("DATABASE_URL") for key in values)
    for service in SERVICES:
        env_path = output / f"{service}.yaml"
        validate_service_environment(service, env_path)
        ServiceProfile(service, IMAGE, "asia-southeast1", env_path).command()
        WorkerJob(service, IMAGE, "asia-southeast1", env_path).command()
    render_gateway_service(
        project_number="123456789012", region="asia-southeast1", gateway_image=IMAGE,
        web_image=IMAGE, config_file=output / "gateway.yaml",
    )
    core = yaml.safe_load((output / "core.yaml").read_text(encoding="utf-8"))
    assert json.loads(core["CORS_ORIGINS"]) == ["https://lumi.example.edu"]
    trust = json.loads(core["SERVICE_JWT_TRUSTED_KEYS_JSON"])
    assert trust
    assert all("public_key_pem" in item and "public_key_file" not in item for item in trust.values())
    assert core["SERVICE_JWT_PRIVATE_KEY_FILE"] == "/var/run/lumi/service-jwt.pem"
    document = yaml.safe_load((output / "document.yaml").read_text(encoding="utf-8"))
    assert document["DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS"] == "3"
    learning = yaml.safe_load((output / "learning.yaml").read_text(encoding="utf-8"))
    assert learning["LEARNING_ENVIRONMENT"] == "service"
    ai = yaml.safe_load((output / "ai.yaml").read_text(encoding="utf-8"))
    assert json.loads(ai["AI_CORS_ORIGINS"]) == ["https://lumi.example.edu"]
    assert ai["AI_BUDGET_LEDGER_BACKEND"] == "postgres"
    assert ai["AI_OCR_BACKEND"] == "disabled"
    assert ai["AI_OCR_EXTERNAL_API_KEY_FILE"] == "/run/secrets/ai-openrouter.key"
    assert ai["AI_OCR_EXTERNAL_MODEL"] == "mistralai/mistral-small-3.2-24b-instruct"
    assert ai["AI_OCR_EXTERNAL_OPENROUTER_PROVIDER"] == "DeepInfra"
    assert ai["LLAMA_MODE"] == "disabled"


def test_smtp_port_is_rendered_as_a_cloud_run_string_environment_value(tmp_path):
    generated = provision(tmp_path / "signing", inline_public_keys=True)
    smtp = tmp_path / "smtp.yaml"
    smtp.write_text(
        yaml.safe_dump(
            {
                "SMTP_HOST": "smtp.example.test",
                "SMTP_PORT": "587",
                "SMTP_FROM": "lumi@example.test",
                "SMTP_SECURITY": "starttls",
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "profiles"
    render_environment_files(
        generated_env=Path(generated["env_file"]),
        service_origins=_origins_file(tmp_path),
        web_origin="https://lumi.example.edu",
        region="asia-southeast1",
        document_bucket="lumi-mvp-documents-test",
        ai_bucket="lumi-mvp-ai-artifacts-test",
        clamav_bucket="lumi-mvp-clamav-signatures-test",
        output_dir=output,
        smtp_config=smtp,
    )

    core = yaml.safe_load((output / "core.yaml").read_text(encoding="utf-8"))
    assert core["SMTP_PORT"] == "587"
    assert isinstance(core["SMTP_PORT"], str)


def test_cloudrun_environment_generator_rejects_file_based_trust_and_invalid_origins(tmp_path):
    generated = provision(tmp_path / "signing")
    with pytest.raises(ValueError, match="public_key_pem"):
        render_environment_files(
            generated_env=Path(generated["env_file"]),
            service_origins=_origins_file(tmp_path), web_origin="https://lumi.example.edu",
            region="asia-southeast1", document_bucket="doc-bucket", ai_bucket="ai-bucket",
            clamav_bucket="sig-bucket", output_dir=tmp_path / "profiles",
        )
    generated_inline = provision(tmp_path / "inline", inline_public_keys=True)
    origins = tmp_path / "bad-origins.json"
    origins.write_text(json.dumps({service: "http://service" for service in SERVICES}), encoding="utf-8")
    with pytest.raises(ValueError, match="Cloud Run HTTPS origin"):
        render_environment_files(
            generated_env=Path(generated_inline["env_file"]),
            service_origins=origins, web_origin="https://lumi.example.edu",
            region="asia-southeast1", document_bucket="doc-bucket", ai_bucket="ai-bucket",
            clamav_bucket="sig-bucket", output_dir=tmp_path / "bad-profiles",
        )
