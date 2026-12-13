import json

from services.rag.citations.answerability import BinaryAnswerabilityVerifier


def _evidence():
    text = "Paris là thủ đô của Pháp."
    return [{"id": "S1", "text": text,
             "record": {"source_id": "doc:paris", "text": text,
                        "source_spans": [{"start": 0, "end": len(text),
                                          "source_start": 0, "source_end": len(text)}]}}]


def _answer():
    return {"status": "answered", "claims": [
        {"text": "Paris", "evidence": [{"id": "S1"}]},
        {"text": "Marseille", "evidence": [{"id": "S1"}]},
    ]}


class Generator:
    def __init__(self, decisions):
        self.decisions = decisions
        self.calls = 0

    def generate(self, messages, schema):
        self.calls += 1
        assert "subject, relation, time, location and every qualifier jointly" in messages[0]["content"]
        return {"finish_reason": "stop", "text": json.dumps({"decisions": self.decisions})}


def test_binary_verifier_filters_only_unanswerable_claims():
    generator = Generator([
        {"claim_id": "C1", "answerable": True},
        {"claim_id": "C2", "answerable": False},
    ])
    result = BinaryAnswerabilityVerifier(generator).verify("Thủ đô Pháp là gì?", _answer(), _evidence())

    assert result["state"] == "completed"
    assert [claim["text"] for claim in result["claims"]] == ["Paris"]
    assert result["all_filtered"] is False
    assert result["verification_mode"] == "binary_answerability"
    assert result["decisions"][0]["answerable"] is True
    assert result["decisions"][1]["answerable"] is False


def test_binary_verifier_can_filter_every_claim_without_rewriting_them():
    generator = Generator([
        {"claim_id": "C1", "answerable": False},
        {"claim_id": "C2", "answerable": False},
    ])
    result = BinaryAnswerabilityVerifier(generator).verify("Thủ đô Pháp là gì?", _answer(), _evidence())

    assert result["state"] == "completed"
    assert result["claims"] == []
    assert result["all_filtered"] is True
    assert result["answer"] == ""


def test_binary_verifier_fails_closed_on_incomplete_decisions():
    generator = Generator([{"claim_id": "C1", "answerable": True}])
    result = BinaryAnswerabilityVerifier(generator).verify("Thủ đô Pháp là gì?", _answer(), _evidence())

    assert result["state"] == "verifier_error"
    assert result["error_code"] == "decision_set_incomplete"
    assert result["claims"] == []


def test_binary_verifier_skips_existing_abstention():
    generator = Generator([])
    result = BinaryAnswerabilityVerifier(generator).verify(
        "Thủ đô Pháp là gì?", {"status": "insufficient_evidence", "claims": []}, _evidence(),
    )

    assert result["state"] == "not_needed"
    assert generator.calls == 0

