import pytest

from tasks.testing.cloudrun_mvp_switch import (
    PROJECT,
    cancel_active_worker_executions,
    commands,
)


def test_off_blocks_ingress_before_pausing_queues_and_on_restores_ingress_last():
    off = commands("off", "asia-southeast1", ["lumi-mvp-notification"])
    on = commands("on", "asia-southeast1", ["lumi-mvp-notification"])
    assert off[0][off[0].index("--ingress") + 1] == "internal"
    assert off[1][3] == "pause"
    assert off[-2][4] == "lumi-mvp-ai"
    assert off[-1][4] == "lumi-mvp-ai-worker"
    assert "AI_EXTERNAL_PROVIDER_APPROVED=false" in " ".join(off[-2])
    assert on[0][3] == "resume"
    assert on[1][on[1].index("--ingress") + 1] == "all"
    assert all(command[command.index("--project") + 1] == PROJECT for command in off + on)


def test_off_pauses_schedules_and_on_reconciles_before_resuming_schedules_and_ingress():
    off = commands(
        "off", "asia-southeast1", ["lumi-mvp-learning"],
        scheduler_jobs=["lumi-mvp-recovery"],
    )
    on = commands(
        "on", "asia-southeast1", ["lumi-mvp-learning"],
        scheduler_jobs=["lumi-mvp-recovery"],
        reconciliation_jobs=["lumi-mvp-learning-reconcile"],
    )
    assert off[1][2:5] == ["jobs", "pause", "lumi-mvp-recovery"]
    assert on[1][2:5] == ["jobs", "execute", "lumi-mvp-learning-reconcile"]
    assert on[2][2:5] == ["jobs", "resume", "lumi-mvp-recovery"]
    assert on[3][on[3].index("--ingress") + 1] == "all"


@pytest.mark.parametrize("queues", [[], ["production"], ["lumi-mvp-a", "lumi-mvp-a"]])
def test_rejects_unsafe_queue_names(queues):
    with pytest.raises(ValueError):
        commands("off", "asia-southeast1", queues)


def test_rejects_non_mvp_schedule_and_reconciliation_names():
    with pytest.raises(ValueError):
        commands("off", "asia-southeast1", ["lumi-mvp-a"], scheduler_jobs=["production"])
    with pytest.raises(ValueError):
        commands("on", "asia-southeast1", ["lumi-mvp-a"], reconciliation_jobs=["other-worker"])


def test_external_ai_restore_requires_secret_free_configuration_file(tmp_path):
    config = tmp_path / "ai.yaml"
    config.write_text(
        "CLOUD_RUN_IAM_AUTH_ENABLED: 'true'\nAI_BUDGET_LEDGER_BACKEND: postgres\n"
        "LLAMA_MODE: openai_compatible\nAI_EXTERNAL_PROVIDER_APPROVED: true\n"
        "AI_OCR_EXTERNAL_API_KEY_FILE: /run/secrets/ocr-key\n"
        "AI_RERANKER_EXTERNAL_MAX_REQUEST_TOKENS: 8192\n"
        "AI_EMBEDDING_TOKENIZER_ENCODING: cl100k_base\n"
        "SERVICE_JWT_TRUSTED_KEYS_JSON: '{\"issuer\":{\"scopes\":[\"read\",\"write\"]}}'\n"
        "LLM_CONTEXT_TOKENS: 32768\n",
        encoding="utf-8",
    )
    plan = commands("on", "asia-southeast1", ["lumi-mvp-ai"], ai_configuration=str(config))
    assert plan[-3][4] == "lumi-mvp-ai"
    assert plan[-2][4] == "lumi-mvp-ai-worker"
    env_arg = next(arg for arg in plan[-3] if arg.startswith("--update-env-vars="))
    assert env_arg.startswith("--update-env-vars=^~^")
    assert "LLM_CONTEXT_TOKENS=32768" in env_arg
    assert "AI_EXTERNAL_PROVIDER_APPROVED=true" in env_arg
    assert "SERVICE_JWT_TRUSTED_KEYS_JSON" not in env_arg
    assert "CLOUD_RUN_IAM_AUTH_ENABLED" not in env_arg
    assert "--env-vars-file" not in plan[-3]
    config.write_text("AI_OCR_EXTERNAL_MODEL: 'invalid~delimiter'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reserved gcloud update delimiter"):
        commands("on", "asia-southeast1", ["lumi-mvp-ai"], ai_configuration=str(config))
    config.write_text("AI_OCR_EXTERNAL_API_KEY: sk-or-v1-leak\n", encoding="utf-8")
    with pytest.raises(ValueError, match="secret payload"):
        commands("on", "asia-southeast1", ["lumi-mvp-ai"], ai_configuration=str(config))


def test_off_cancels_only_running_mvp_job_executions_and_keeps_database_rows(monkeypatch):
    calls = []

    class Result:
        stdout = '[{"metadata":{"name":"projects/p/locations/r/jobs/lumi-mvp-ai-worker/executions/exec-running"},"status":{}},{"metadata":{"name":"exec-done"},"status":{"completionTime":"2026-12-05T00:00:00Z"}}]'

    def run(command, **kwargs):
        calls.append(command)
        return Result()

    monkeypatch.setattr("tasks.testing.cloudrun_mvp_switch.run_gcloud", run)
    cancelled = cancel_active_worker_executions("asia-southeast1", ["lumi-mvp-ai-worker"])
    assert cancelled == ["exec-running"]
    assert calls[0][3:6] == ["executions", "list", "--job"]
    assert calls[1][3:6] == ["executions", "cancel", "exec-running"]
