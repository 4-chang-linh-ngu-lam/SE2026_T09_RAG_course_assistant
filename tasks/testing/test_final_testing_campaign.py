import json

from tasks.testing import final_testing_campaign as campaign


def test_campaign_preflight_accepts_only_loopback_testing_database_urls(tmp_path, monkeypatch):
    testing = tmp_path / "testing.env"
    testing.write_text("LUMI_ENVIRONMENT=testing\n", encoding="utf-8")
    acceptance = tmp_path / "acceptance.env"
    values = {
        "TEST_DATABASE_URL": "postgresql+psycopg://tester:secret@127.0.0.1:5432/lumi_test_core",
        "DOCUMENT_TEST_DATABASE_URL": "postgresql+psycopg://tester:secret@127.0.0.1:5432/lumi_test_document",
        "CORE_TEST_DATABASE_URL": "postgresql+psycopg://tester:secret@127.0.0.1:5432/lumi_test_core",
        "UNRELATED_TEST_DATABASE_URL": "postgresql+psycopg://tester:secret@127.0.0.1:5432/lumi_test_unrelated",
        "AI_TEST_DATABASE_URL": "postgresql+psycopg://tester:secret@127.0.0.1:5432/lumi_test_ai",
        "DOCUMENT_DATABASE_URL": "postgresql+psycopg://document:secret@127.0.0.1:5432/lumi_document",
        "DOCUMENT_TEST_DATABASE_DISPOSABLE": "true",
    }
    acceptance.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    testing.chmod(0o600)
    acceptance.chmod(0o600)
    monkeypatch.setattr(campaign, "ENV_FILE", testing)
    monkeypatch.setattr(campaign, "ACCEPTANCE_ENV", acceptance)
    monkeypatch.setattr(campaign.platform, "system", lambda: "Linux")
    monkeypatch.setattr(campaign, "_is_root", lambda: True)
    monkeypatch.setattr(campaign, "_private_file", lambda _path: True)
    monkeypatch.setattr(campaign.sys, "version_info", (3, 12, 1))
    monkeypatch.setattr(campaign, "_available_memory_gib", lambda: 24.0)

    result = campaign._validate_host()

    assert result["acceptance_database_urls"] == "configured (values withheld)"
    assert "secret" not in json.dumps(result)


def test_campaign_preflight_rejects_non_loopback_database_even_if_named_testing(tmp_path, monkeypatch):
    testing = tmp_path / "testing.env"
    testing.write_text("LUMI_ENVIRONMENT=testing\n", encoding="utf-8")
    acceptance = tmp_path / "acceptance.env"
    values = {
        "TEST_DATABASE_URL": "postgresql://tester:secret@db.example.com/lumi_test_core",
        "DOCUMENT_TEST_DATABASE_URL": "postgresql://tester:secret@127.0.0.1/lumi_test_document",
        "CORE_TEST_DATABASE_URL": "postgresql://tester:secret@127.0.0.1/lumi_test_core",
        "UNRELATED_TEST_DATABASE_URL": "postgresql://tester:secret@127.0.0.1/lumi_test_unrelated",
        "AI_TEST_DATABASE_URL": "postgresql://tester:secret@127.0.0.1/lumi_test_ai",
        "DOCUMENT_DATABASE_URL": "postgresql://document:secret@127.0.0.1/lumi_document",
        "DOCUMENT_TEST_DATABASE_DISPOSABLE": "true",
    }
    acceptance.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    testing.chmod(0o600)
    acceptance.chmod(0o600)
    monkeypatch.setattr(campaign, "ENV_FILE", testing)
    monkeypatch.setattr(campaign, "ACCEPTANCE_ENV", acceptance)
    monkeypatch.setattr(campaign.platform, "system", lambda: "Linux")
    monkeypatch.setattr(campaign, "_is_root", lambda: True)
    monkeypatch.setattr(campaign, "_private_file", lambda _path: True)
    monkeypatch.setattr(campaign.sys, "version_info", (3, 12, 1))
    monkeypatch.setattr(campaign, "_available_memory_gib", lambda: 24.0)

    try:
        campaign._validate_host()
    except RuntimeError as error:
        assert "loopback PostgreSQL" in str(error)
        assert "secret" not in str(error)
    else:
        raise AssertionError("non-loopback database target was accepted")


def test_stage_never_reports_skips_or_blocked_json_records_as_pass(monkeypatch, tmp_path):
    class Result:
        returncode = 0
        stdout = b"2 passed, 1 skipped\n{\"status\": \"BLOCKED\", \"skipped\": 2}\n"
        stderr = b""

    monkeypatch.setattr(campaign.subprocess, "run", lambda *args, **kwargs: Result())

    result = campaign._stage("evidence", ["pytest"], 5, env={}, cwd=tmp_path)

    assert result["status"] == "PARTIAL"
    assert result["skipped"] == 3
    assert result["nonpass_records"] == ["BLOCKED"]


def test_environment_fingerprint_tracks_runtime_config_without_hashing_credentials(tmp_path, monkeypatch):
    testing = tmp_path / "testing.env"
    acceptance = tmp_path / "acceptance.env"
    testing.write_text("LUMI_ENVIRONMENT=testing\nAI_QA_JUDGE_ENABLED=false\nCORE_DATABASE_URL=postgresql://user:secret@127.0.0.1:5432/lumi_core\n", encoding="utf-8")
    acceptance.write_text("RECOVERY_OWNER_ACCEPTED=false\n", encoding="utf-8")
    monkeypatch.setattr(campaign, "ENV_FILE", testing)
    monkeypatch.setattr(campaign, "ACCEPTANCE_ENV", acceptance)

    first = campaign._environment_fingerprint(ramp_seconds=600, skip_load=False)
    testing.write_text("LUMI_ENVIRONMENT=testing\nAI_QA_JUDGE_ENABLED=false\nCORE_DATABASE_URL=postgresql://user:changed@127.0.0.1:5432/lumi_core\n", encoding="utf-8")
    same_credential_change = campaign._environment_fingerprint(ramp_seconds=600, skip_load=False)
    testing.write_text("LUMI_ENVIRONMENT=testing\nAI_QA_JUDGE_ENABLED=true\nCORE_DATABASE_URL=postgresql://user:changed@127.0.0.1:5432/lumi_core\n", encoding="utf-8")
    runtime_change = campaign._environment_fingerprint(ramp_seconds=600, skip_load=False)

    assert first == same_credential_change
    assert runtime_change != first
    assert campaign._environment_fingerprint(ramp_seconds=300, skip_load=False) != runtime_change
    assert campaign._environment_fingerprint(ramp_seconds=600, skip_load=True) != runtime_change


def test_fixture_fingerprint_tracks_resources_and_excludes_synthetic_passwords(tmp_path, monkeypatch):
    testing = tmp_path / ".testing"
    (testing / "fixtures").mkdir(parents=True)
    (testing / "fixtures" / "core-manifest.json").write_text(
        json.dumps({"namespace": "ns", "users": [{"user_id": "u1", "username": "student", "password": "first"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(campaign, "TESTING_DIR", testing)

    first = campaign._fixture_fingerprint()
    core_path = testing / "fixtures" / "core-manifest.json"
    core_path.write_text(
        json.dumps({"namespace": "ns", "users": [{"user_id": "u1", "username": "student", "password": "second"}]}),
        encoding="utf-8",
    )
    same_resources = campaign._fixture_fingerprint()
    core_path.write_text(
        json.dumps({"namespace": "ns", "users": [{"user_id": "u2", "username": "student", "password": "second"}]}),
        encoding="utf-8",
    )
    changed_resources = campaign._fixture_fingerprint()

    assert first == same_resources
    assert changed_resources != first


def test_campaign_resume_discards_evidence_when_commit_or_environment_fingerprint_changes(tmp_path, monkeypatch):
    evidence = tmp_path / "campaign.json"
    evidence.write_text(json.dumps({
        "candidate_sha": "candidate-a",
        "environment_fingerprint": "environment-a",
        "stages": [{"stage": "unit", "status": "PASS"}],
    }), encoding="utf-8")
    monkeypatch.setattr(campaign, "EVIDENCE", evidence)

    assert campaign._load_evidence("candidate-a", "environment-a")["stages"]
    assert campaign._load_evidence("candidate-b", "environment-a")["stages"] == []
    assert campaign._load_evidence("candidate-a", "environment-b")["stages"] == []
