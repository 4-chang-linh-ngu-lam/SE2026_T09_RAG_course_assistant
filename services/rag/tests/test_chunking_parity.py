"""Behavior parity between the extracted chunking stage and its prototype.

This test is intentionally strict. Until the extraction is proven equivalent,
the prototype in ``tools/idp`` is the reference implementation. Any future
algorithm change should update the fixtures and expected behavior in a separate
change with an explicit evaluation result.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
TOOLS_ROOT = REPOSITORY_ROOT / "tools"
if str(TOOLS_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_ROOT))

from services.rag.chunking import chunk_text as extracted_chunk_text  # noqa: E402
from services.rag.chunking import validate_chunking as extracted_validate_chunking  # noqa: E402
from services.rag.chunking.token_budget import Utf8Budget  # noqa: E402


FIXTURES = {
    "structured_lesson": (
        "# Chương 1\n\n"
        "## Bài 1\n\nMở đầu.\n\n"
        "### I. Kiến thức\n\n1. Đây là bước thực hiện.\n\n"
        "### II. Vận dụng\n\nCâu hỏi.\n\n"
        "## Bài 2\n\nNội dung khác."
    ),
    "long_vietnamese_units": (
        "# Khoa học\n\n"
        + "\n\n".join(
            [
                "Nhiệt độ là −10 °C. Diện tích 12 m²; thể tích 3 m³. " * 5
                for _ in range(4)
            ]
        )
    ),
    "protected_blocks": (
        "# Unit\n\n"
        "| Đại lượng | Giá trị |\n|---|---|\n| a | 2 |\n\n"
        "$$\nx = 2\n$$\n\n"
        "```text\n"
        + "code " * 100
        + "\n```"
    ),
    "plain_text": "BÀI 1\n\n1. Một bước.\n\nCHƯƠNG II\n\nMột đoạn.",
}


def _stable_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@pytest.mark.parametrize("fixture_name", sorted(FIXTURES))
@pytest.mark.parametrize("split_strategy", ["greedy", "cost"])
def test_extracted_chunking_is_byte_for_byte_parity(
    fixture_name: str, split_strategy: str
) -> None:
    prototype = pytest.importorskip(
        "idp.chunking",
        reason="the legacy chunking prototype is not included in the consolidated tree",
    )
    prototype_token_budget = pytest.importorskip(
        "idp.token_budget",
        reason="the legacy chunking prototype is not included in the consolidated tree",
    )
    text = FIXTURES[fixture_name]
    options = {"split_strategy": split_strategy}
    if split_strategy == "cost":
        options["boundary_policy"] = {"min_budget": 0, "target_budget": 64}
    expected = prototype.chunk_text(
        text,
        source_id=f"parity:{fixture_name}",
        counter=prototype_token_budget.Utf8Budget(),
        max_tokens=80,
        format="text" if fixture_name == "plain_text" else "markdown",
        **options,
    )
    extracted = extracted_chunk_text(
        text,
        source_id=f"parity:{fixture_name}",
        counter=Utf8Budget(),
        max_tokens=80,
        format="text" if fixture_name == "plain_text" else "markdown",
        **options,
    )

    assert _stable_json(extracted) == _stable_json(expected)
    assert not prototype.validate_chunking(expected, text, prototype_token_budget.Utf8Budget())
    assert not extracted_validate_chunking(extracted, text, Utf8Budget())
