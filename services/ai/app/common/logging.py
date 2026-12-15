import logging
import re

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
        "stale_state_recovered",
        "quiz_export_retried",
        "quiz_job_recovered",
        "quiz_job_recovery_exhausted",
        "index_generations_collected",
        "idle_models_unloaded",
        "index_build_inline_failed",
        "index_build_exhausted",
        "ingestion_source_retry",
        "ingestion_source_dependency_retry",
        "ingestion_index_dependency_retry",
        "ingestion_index_not_ready",
        "ingestion_app_rejected",
        "ingestion_runtime_rejected",
        "ingestion_canonical_report_rejected",
        "ingestion_canonical_structure_rejected",
        "ingestion_canonical_quality_rejected",
        "ingestion_canonical_review_rejected",
        "ingestion_canonical_output_validation_rejected",
        "ingestion_canonical_publish_policy_rejected",
        "ingestion_canonical_quality_formula_rejected",
        "ingestion_canonical_quality_layout_rejected",
        "ingestion_canonical_quality_text_confidence_rejected",
        "ingestion_canonical_quality_text_recovery_rejected",
        "ingestion_canonical_quality_text_unscored_rejected",
        "ingestion_canonical_quality_text_rejected",
        "ingestion_canonical_quality_page_rejected",
        "ingestion_partial_publish_review_blocks",
        "tutor_turn_failed",
        "tutor_status_callback_error",
    }
)
_ERROR_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_SAFE_FAILURE_STAGES = frozenset(
    {
        "startup_database",
        "startup_recovery",
        "startup_budget",
        "turn_setup",
        "canonical_cache",
        "generation",
        "citation_enrichment",
        "authorization_recheck",
        "persistence",
        "response_projection",
    }
)


def error_fields(exc: BaseException) -> dict:
    """``extra`` for an operational event: the exception's class and HTTP status only.

    The message of an exception can quote a question, an excerpt or a secret, so it
    is never logged; the class name tells an operator which failure to look for.
    """
    fields: dict = {"error_type": type(exc).__name__}
    status = getattr(exc, "status_code", None)
    if type(status) is int:
        fields["status_code"] = status
    return fields


def _safe_suffix(record: logging.LogRecord) -> str:
    error_type = getattr(record, "error_type", None)
    if not (isinstance(error_type, str) and _ERROR_TYPE.fullmatch(error_type)):
        return ""
    suffix = f" error_type={error_type}"
    status = getattr(record, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        suffix += f" status={status}"
    failure_stage = getattr(record, "failure_stage", None)
    if isinstance(failure_stage, str) and failure_stage in _SAFE_FAILURE_STAGES:
        suffix += f" stage={failure_stage}"
    return suffix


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
        # Set on every published record: the formatter always reads it.
        record.safe_suffix = _safe_suffix(record) if record.name == logger.name else ""
        return True


def server_log_config() -> dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"redact": {"()": RedactionFilter}},
        "formatters": {"safe": {"format": "%(levelname)s %(message)s%(safe_suffix)s"}},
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
