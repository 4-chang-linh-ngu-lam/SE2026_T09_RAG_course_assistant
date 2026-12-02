from tasks.testing import fault_injection


def test_recovery_runtime_faults_are_blocked_until_both_owners_accept():
    assert not fault_injection._owners_accepted({})
    assert not fault_injection._owners_accepted({"AI_OWNER_RECOVERY_ACCEPTED": "true"})
    assert not fault_injection._owners_accepted({"DOCUMENT_OWNER_RECOVERY_ACCEPTED": "true"})
    assert fault_injection._owners_accepted({
        "AI_OWNER_RECOVERY_ACCEPTED": "true",
        "DOCUMENT_OWNER_RECOVERY_ACCEPTED": "true",
    })

    results = fault_injection._owner_blocked_results()

    assert {record["scenario"] for record in results} == set(fault_injection.SCENARIOS)
    assert all(record["status"] == "BLOCKED" for record in results)


def test_recovery_worker_fault_profile_is_deterministic_and_keyless(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "inherited-should-not-be-used")

    env = fault_injection._worker_env(30)

    assert env["AI_TESTING_RECOVERY_DELAY_SECONDS"] == "30"
    assert env["AI_STALE_OPERATION_SECONDS"] == "30"
    assert env["AI_TESTING_CONTROLLED_GENERATOR_ENABLED"] == "true"
    assert env["AI_TESTING_GENERATOR_FAULT_MODE"] == "none"
    assert env["AI_TESTING_LLM_API_BASE"] == ""
    assert env["AI_TESTING_LLM_API_KEY"] == ""
    assert env["AI_TESTING_LLM_API_KEY_FILE"] == ""


def test_fault_evidence_environment_fingerprint_redacts_url_credentials_and_secrets():
    public = fault_injection._public_environment({
        "CORE_DATABASE_URL": "postgresql://tester:private@127.0.0.1:5432/lumi_test_core",
        "AI_OPENROUTER_API_KEY": "private-key",
        "LUMI_ENVIRONMENT": "testing",
    })

    assert public == {
        "CORE_DATABASE_URL": "postgresql://127.0.0.1:5432/lumi_test_core",
        "LUMI_ENVIRONMENT": "testing",
    }
    assert "private" not in str(public)
