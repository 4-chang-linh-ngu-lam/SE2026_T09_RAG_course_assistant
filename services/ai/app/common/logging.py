import logging

logger = logging.getLogger("app.ai")

SAFE_EVENTS = frozenset(
    {
        "service_started",
        "service_stopped",
        "startup_failed",
        "request_failed",
        "dependency_unready",
        "worker_cycle_completed",
        "worker_cycle_failed",
        "ingestion_source_http_rejected",
        "ingestion_source_metadata_rejected",
        "ingestion_source_checksum_rejected",
        "ingestion_source_retry",
        "ingestion_source_dependency_retry",
        "ingestion_index_dependency_retry",
        "ingestion_index_corpus_build_started",
        "ingestion_index_corpus_build_completed",
        "ingestion_index_artifact_published",
        "ingestion_index_generation_published",
        "ingestion_index_embedding_unavailable",
        "ingestion_index_local_root_unavailable",
        "ingestion_index_artifact_publish_unavailable",
        "ingestion_index_artifact_publish_failed",
        "ingestion_index_generation_publish_unavailable",
        "ingestion_index_generation_publish_failed",
        "ingestion_index_corpus_build_failed",
        "ingestion_index_corpus_pre_embedding_failed",
        "ingestion_index_corpus_post_embedding_failed",
        "ingestion_index_corpus_failure_embedding_dimensions",
        "ingestion_index_corpus_failure_embedding_model",
        "ingestion_index_corpus_failure_embedding_model_alias",
        "ingestion_index_corpus_failure_embedding_item_count",
        "ingestion_index_corpus_failure_embedding_indexes",
        "ingestion_index_corpus_failure_embedding_norm",
        "ingestion_index_corpus_failure_embedding_usage",
        "ingestion_index_corpus_failure_embedding_transport",
        "ingestion_index_corpus_failure_budget_rate_limit",
        "ingestion_index_corpus_failure_validation",
        "ingestion_index_corpus_failure_io",
        "ingestion_pipeline_retry",
        "ingestion_canonical_input_rejected",
        "ingestion_canonical_quality_rejected",
        "ingestion_canonical_quality_formula_rejected",
        "ingestion_canonical_quality_text_rejected",
        "ingestion_canonical_quality_text_confidence_rejected",
        "ingestion_canonical_quality_text_recovery_rejected",
        "ingestion_canonical_quality_text_unscored_rejected",
        "ingestion_canonical_quality_layout_rejected",
        "ingestion_canonical_quality_page_rejected",
        "ingestion_canonical_report_rejected",
        "ingestion_canonical_structure_rejected",
        "ingestion_canonical_review_rejected",
        "ingestion_canonical_output_validation_rejected",
        "ingestion_canonical_publish_policy_rejected",
        "ingestion_canonical_output_rejected",
        "ingestion_canonical_schema_rejected",
        "ingestion_index_not_ready",
        "ingestion_dependency_retry",
        "ingestion_app_rejected",
        "ingestion_runtime_rejected",
        "ai_task_dispatch_permission_denied",
        "ai_task_dispatch_conflict",
        "ai_task_dispatch_rate_limited",
        "ai_task_dispatch_provider_unavailable",
        "ai_task_dispatch_unconfirmed",
        "ai_task_dispatch_invalid_target",
        "stale_state_recovered",
        "quiz_export_retried",
        "quiz_job_recovered",
        "tutor_turn_unexpected_canonical_cache_error",
        "tutor_turn_unexpected_enrichment_error",
        "tutor_turn_unexpected_generation_error",
        "tutor_turn_unexpected_persistence_error",
        "tutor_turn_unexpected_projection_error",
        "tutor_turn_unexpected_reauthorization_error",
        "tutor_turn_unexpected_start_error",
    }
)


class RedactionFilter(logging.Filter):
    """Only publish fixed operational events. Arbitrary text can include chat or secrets."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.error" and record.levelno >= logging.ERROR:
            record.msg = "server_error"
        elif not (
            record.name == logger.name and isinstance(record.msg, str) and record.msg in SAFE_EVENTS
        ):
            return False
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def server_log_config() -> dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"redact": {"()": RedactionFilter}},
        "formatters": {"safe": {"format": "%(levelname)s %(message)s"}},
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "filters": ["redact"],
                "formatter": "safe",
            }
        },
        "loggers": {
            name: {"handlers": [], "propagate": True, "level": "INFO"}
            for name in ("app.ai", "uvicorn", "uvicorn.error", "uvicorn.access")
        },
        "root": {"handlers": ["console"], "level": "INFO"},
    }
