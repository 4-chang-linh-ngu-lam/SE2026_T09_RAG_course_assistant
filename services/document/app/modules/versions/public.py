"""Version interfaces for callers that have already checked document access."""

from app.modules.versions.figures import figure_png as _figure_png
from app.modules.versions.idp_runner import probe_idp_runtime
from app.modules.versions.processing import process_next_version
from app.modules.versions.projection import (
    PROJECTION_VERSION,
    canonical_to_markdown,
    locate_spans_in_canonical,
    locate_spans_in_page_ranges,
)
from app.modules.versions.repository import (
    get_serving_version,
    get_version_by_id,
    get_version_by_number,
    get_version_by_version_id,
    latest_status,
    list_success_version_ids,
    serving_file_type,
    serving_version_id,
)
from app.modules.versions.schemas import DocumentVersionDTO, ReaderOutlineEntry, ReaderPage
from app.modules.versions.service import (
    create_pending_version,
    list_versions_with_derived_state,
    load_canonical_artifact,
    load_reader_projection,
    open_original,
    select_viewing_version,
    source_storage_key,
    version_dto,
)


def figure_png(storage, version, block_id: str) -> bytes:
    """PNG crop of a figure block of ``version`` (caller has checked access)."""
    return _figure_png(
        storage, version, block_id, read_original=open_original, load_canonical=load_canonical_artifact
    )


__all__ = [
    "PROJECTION_VERSION",
    "DocumentVersionDTO",
    "ReaderOutlineEntry",
    "ReaderPage",
    "canonical_to_markdown",
    "create_pending_version",
    "figure_png",
    "get_serving_version",
    "get_version_by_id",
    "get_version_by_number",
    "get_version_by_version_id",
    "latest_status",
    "list_success_version_ids",
    "list_versions_with_derived_state",
    "load_canonical_artifact",
    "load_reader_projection",
    "locate_spans_in_canonical",
    "locate_spans_in_page_ranges",
    "open_original",
    "probe_idp_runtime",
    "process_next_version",
    "select_viewing_version",
    "serving_file_type",
    "serving_version_id",
    "source_storage_key",
    "version_dto",
]
