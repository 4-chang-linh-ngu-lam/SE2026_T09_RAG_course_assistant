"""Deterministic generation adapter for explicitly enabled Testing runtimes."""

from __future__ import annotations

import json
import re
import time


class ControlledTestingGenerator:
    """Return a source-bound quick answer without contacting an external provider."""

    context_tokens = 16_384
    output_ceiling = 768

    def __init__(self, *, latency_ms: int = 0, fault_mode: str = "none") -> None:
        self.latency_ms = latency_ms
        self.fault_mode = fault_mode
        self.identity = {
            "adapter": "testing-controlled-grounded-generator-v1",
            "runtime": "isolated-testing-only",
        }

    @staticmethod
    def count_messages(messages: list[dict[str, str]]) -> int:
        return sum(len(message.get("content", "")) for message in messages) // 4 + 16

    @staticmethod
    def _contains_key(value: object, name: str) -> bool:
        if isinstance(value, dict):
            return name in value or any(
                ControlledTestingGenerator._contains_key(child, name)
                for child in value.values()
            )
        if isinstance(value, list):
            return any(ControlledTestingGenerator._contains_key(child, name) for child in value)
        return False

    @staticmethod
    def _quote(text: str) -> str:
        for candidate in re.split(r"(?<=[.!?;:])\s+|\n+", text.strip()):
            quote = candidate.strip()
            if 1 <= len(quote) <= 600:
                return quote
        quote = text.strip()
        return quote[:600].rstrip() if quote else ""

    def generate(
        self,
        messages: list[dict[str, str]],
        schema: dict,
        *,
        profile,
        max_new_tokens: int,
        seed: int,
    ) -> dict[str, object]:
        del profile, max_new_tokens, seed
        if self.fault_mode == "timeout":
            raise TimeoutError("controlled Testing generator timeout")
        if self.fault_mode == "error":
            raise OSError("controlled Testing generator fault")
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000)
        if len(messages) < 2:
            raise ValueError("controlled Testing generation requires a task payload")
        try:
            payload = json.loads(messages[-1]["content"])
        except (KeyError, TypeError, json.JSONDecodeError):
            raise ValueError("controlled Testing generation payload is invalid") from None
        if payload.get("task") == "judge.entailment":
            statement = payload.get("statement")
            evidence = payload.get("evidence")
            if not isinstance(statement, str) or not isinstance(evidence, list) or not evidence:
                raise ValueError("controlled Testing entailment requires source evidence")
            verdict = "entailed" if any(
                isinstance(item, dict)
                and isinstance(item.get("text"), str)
                and statement.casefold() in item["text"].casefold()
                for item in evidence
            ) else "not_mentioned"
            response = {"verdict": verdict}
            return {
                "text": json.dumps(response, ensure_ascii=False),
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                "seconds": self.latency_ms / 1000,
            }
        if payload.get("task") != "qa.quick":
            raise ValueError("controlled Testing generation supports grounded quick answers and quote entailment only")
        evidence = payload.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("controlled Testing generation requires retrieved source evidence")
        source = next(
            (
                item
                for item in evidence
                if isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and (
                    isinstance(item.get("text"), str)
                    or isinstance(item.get("sentences"), str)
                )
            ),
            None,
        )
        if source is None:
            raise ValueError("controlled Testing generation source evidence is invalid")

        cite = None
        if isinstance(source.get("sentences"), str):
            match = re.search(r"^\[(S\d+\.\d+)\]\s+(.+)$", source["sentences"], re.MULTILINE)
            if match:
                cite, quote = match.group(1), self._quote(match.group(2))
            else:
                raise ValueError("controlled Testing generation found no numbered source sentence")
        else:
            quote = self._quote(source["text"])
        if not quote:
            raise ValueError("controlled Testing generation found no quotable source text")
        claim = {"text": quote, "basis": "source"}
        if cite is not None and self._contains_key(schema, "cite"):
            claim["cite"] = [cite]
        else:
            claim["evidence"] = [{"id": source["id"], "quote": quote}]
        response = {
            "status": "answered",
            "claims": [claim],
            "missing_parts": [],
        }
        return {
            "text": json.dumps(response, ensure_ascii=False),
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 0, "completion_tokens": 0},
            "seconds": self.latency_ms / 1000,
        }
