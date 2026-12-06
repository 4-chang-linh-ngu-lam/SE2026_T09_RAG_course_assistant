import pytest

from tasks.testing.cloudrun_iam_bindings import (
    PROJECT,
    SCHEDULER_SERVICE_ACCOUNTS,
    SERVICES,
    render_bindings,
)


def test_cloudrun_iam_plan_is_mvp_scoped_and_never_makes_backend_public():
    plan = render_bindings("123456789012")
    assert plan
    for command in plan:
        assert command[command.index("--project") + 1] == PROJECT
        assert "allUsers" not in command
        assert "allAuthenticatedUsers" not in command
    service_targets = {
        command[4]
        for command in plan
        if command[1:4] == ["run", "services", "add-iam-policy-binding"]
    }
    assert service_targets == {f"lumi-mvp-{name}" for name in SERVICES}
    service_bindings = [
        command for command in plan
        if command[1:4] == ["run", "services", "add-iam-policy-binding"]
    ]
    assert all(command[command.index("--region") + 1] == "asia-southeast1" for command in service_bindings)
    assert any(
        command[4] == "lumi-mvp-learning"
        and command[command.index("--member") + 1]
        == f"serviceAccount:lumi-mvp-notification@{PROJECT}.iam.gserviceaccount.com"
        and command[command.index("--role") + 1] == "roles/run.invoker"
        for command in service_bindings
    )


def test_cloud_tasks_service_agent_only_gets_token_user_binding_on_mvp_signers():
    plan = render_bindings("123456789012")
    token_bindings = [
        command for command in plan
        if any("gcp-sa-cloudtasks.iam.gserviceaccount.com" in part for part in command)
    ]
    assert len(token_bindings) == len(SERVICES)
    assert all(command[command.index("--role") + 1] == "roles/iam.serviceAccountUser" for command in token_bindings)


def test_scheduler_job_invoke_and_oauth_impersonation_are_scoped_per_service():
    plan = render_bindings("123456789012")
    scheduler_bindings = [
        command for command in plan
        if any("gcp-sa-cloudscheduler.iam.gserviceaccount.com" in part for part in command)
    ]
    assert len(scheduler_bindings) == len(SERVICES)
    assert all(command[command.index("--role") + 1] == "roles/iam.serviceAccountUser" for command in scheduler_bindings)
    assert all(len(account_id) <= 30 for account_id in SCHEDULER_SERVICE_ACCOUNTS.values())


def test_ai_provider_secret_access_is_opt_in_and_scoped_to_ai_runtime():
    plan = render_bindings("123456789012", include_ai_provider_secrets=True)
    provider_bindings = [
        command for command in plan
        if "provider-key" in " ".join(command) and "lumi-mvp-ai-" in " ".join(command)
    ]
    assert len(provider_bindings) == 4
    assert all("serviceAccount:lumi-mvp-ai@lumi-mvp-se2026-20261205.iam.gserviceaccount.com" in command for command in provider_bindings)


@pytest.mark.parametrize("value", ["", "project-123", "123", "123456789012;delete"])
def test_rejects_non_numeric_project_number(value):
    with pytest.raises(ValueError):
        render_bindings(value)
