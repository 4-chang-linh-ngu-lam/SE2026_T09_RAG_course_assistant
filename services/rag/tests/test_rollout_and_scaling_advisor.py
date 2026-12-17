"""Tests for GenerationRolloutService, ScalingAdvisor, AlertHandler, and observability configs."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import HTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from rag.contracts.indexing import IndexingKey
from rag.ingestion.rollout import (
    GenerationRolloutService,
    activate_generation,
    prepare_generation,
    rollback_generation,
)
from rag.worker.scaling_advisor import ScalingAdvisor
from rag.worker.webhook_receiver import AlertHandler, extract_alert_names

DOCKER_DIR = Path(__file__).resolve().parents[1] / "docker"


class _FakeIndexingRepo:
    def __init__(self):
        self.generations: dict[str, dict] = {}
        self.deleted_collections: list[str] = []

    def create_generation(self, name: str, *, status: str = "BUILDING", configuration: dict):
        gid = str(uuid4())
        now = datetime.now(UTC)
        row = {
            "id": gid,
            "name": name,
            "status": status,
            "configuration": dict(configuration),
            "created_at": now,
            "updated_at": now,
        }
        self.generations[gid] = row
        return row

    def get_generation(self, generation_id):
        return self.generations.get(str(generation_id))

    def active_generation(self):
        return next(
            (g for g in self.generations.values() if g["status"] == "ACTIVE"),
            None,
        )

    def activate_generation(self, generation_id, expected_keys, *, retire_generation_id=None):
        if not expected_keys:
            raise ValueError("coverage gate requires expected keys")
        gid = str(generation_id)
        for gen in self.generations.values():
            if gen["status"] == "ACTIVE":
                gen["status"] = "RETIRED"
                gen["updated_at"] = datetime.now(UTC)
        if retire_generation_id is not None:
            ret = self.generations[str(retire_generation_id)]
            ret["status"] = "RETIRED"
            ret["updated_at"] = datetime.now(UTC)
        target = self.generations[gid]
        target["status"] = "ACTIVE"
        target["updated_at"] = datetime.now(UTC)
        return target

    def rollback_generation(self, target_generation_id=None):
        retired = [g for g in self.generations.values() if g["status"] == "RETIRED"]
        if not retired:
            raise RuntimeError("no RETIRED generation available")
        target = (
            self.generations[str(target_generation_id)]
            if target_generation_id
            else retired[-1]
        )
        for gen in self.generations.values():
            if gen["status"] == "ACTIVE":
                gen["status"] = "RETIRED"
        target["status"] = "ACTIVE"
        return target


class _FakeQdrant:
    def __init__(self):
        self.deleted: list[str] = []

    def delete_collection(self, *, generation_id):
        self.deleted.append(str(generation_id))
        return True


def test_rollout_service_lifecycle_gates_and_grace_contract():
    repo = _FakeIndexingRepo()
    qdrant = _FakeQdrant()
    service = GenerationRolloutService(repo, qdrant_index=qdrant)

    g1 = service.prepare("G1", configuration={"model": "bge-m3"})["generation"]
    key1 = IndexingKey(str(uuid4()), "a" * 64, {"chunk": "v10"})
    repo.activate_generation(g1["id"], [key1])

    g2_prep = prepare_generation(repo, "G2", configuration={"model": "bge-m3-v2"})
    assert g2_prep["publication_unchanged"] is True
    g2 = g2_prep["generation"]

    expand_res = service.expand(
        g2["id"],
        expected_versions=[{"version_id": key1.document_version_id}],
        index_version_fn=lambda gid, spec: {
            "status": "indexed",
            "run": {"generation_id": str(gid), "status": "VERIFIED"},
        },
    )
    assert expand_res["total"] == 1
    assert expand_res["verified"] == 1

    good_parity = service.parity(
        g1["id"],
        g2["id"],
        queries=[{"query": "secret student prompt must not appear"}],
        retrieve_fn=lambda _gid, _q: ["c1", "c2", "c3"],
        min_overlap=0.8,
    )
    assert good_parity["passed"] is True
    assert "secret student prompt" not in json.dumps(good_parity)

    bad_parity = service.parity(
        g1["id"],
        g2["id"],
        queries=[{"query": "q"}],
        retrieve_fn=lambda gid, _q: ["c1", "c2"] if str(gid) == g1["id"] else ["c9"],
        min_overlap=0.8,
    )
    assert bad_parity["passed"] is False

    with pytest.raises(ValueError, match="quality or parity gate"):
        activate_generation(
            repo,
            g2["id"],
            expected_keys=[key1],
            retire_generation_id=g1["id"],
            quality_gate_passed=False,
        )

    switched = activate_generation(
        repo,
        g2["id"],
        expected_keys=[key1],
        retire_generation_id=g1["id"],
        quality_gate_passed=good_parity["passed"],
    )
    assert switched["status"] == "ACTIVE"
    assert repo.get_generation(g1["id"])["status"] == "RETIRED"

    # Contract inside grace window refuses deletion even when dry_run=False.
    now = datetime.now(UTC)
    early = service.contract(g1["id"], grace_seconds=86400, now=now, dry_run=False)
    assert early["eligible"] is False
    assert early["deleted"] is False
    assert qdrant.deleted == []

    # Rollback atomically reactivates G1 without rebuild.
    rolled = rollback_generation(repo, g1["id"])
    assert rolled["generation_id"] == g1["id"]
    assert repo.get_generation(g2["id"])["status"] == "RETIRED"

    # After 24h grace on RETIRED G2: dry_run leaves intact, apply deletes Qdrant collection.
    repo.generations[g2["id"]]["updated_at"] = now - timedelta(hours=25)
    dry = service.contract(g2["id"], grace_seconds=86400, now=now, dry_run=True)
    assert dry["eligible"] is True
    assert dry["deleted"] is False
    applied = service.contract(g2["id"], grace_seconds=86400, now=now, dry_run=False)
    assert applied["deleted"] is True
    assert qdrant.deleted == [g2["id"]]


def test_scaling_advisor_advisory_only_and_saturation_precedence():
    advisor = ScalingAdvisor(min_workers=1, max_workers=4, queue_age_scale_up_seconds=300)

    scale_up = advisor.recommend(
        current_workers=1,
        oldest_queued_seconds=420,
        queued_jobs=3,
        retry_ratio=0.0,
        stage_p95_seconds=12.0,
    )
    assert scale_up["automatic_action"] is False
    assert scale_up["action"] == "scale_up"
    assert scale_up["recommended_workers"] == 2

    saturated = advisor.recommend(
        current_workers=2,
        oldest_queued_seconds=600,
        queued_jobs=5,
        retry_ratio=0.25,
        stage_p95_seconds=10.0,
        active_alerts=[{"code": "RETRY_STORM", "severity": "warning"}],
    )
    assert saturated["automatic_action"] is False
    assert saturated["action"] == "hold_saturated"
    assert saturated["recommended_workers"] == 2

    scale_down = advisor.recommend(
        current_workers=3,
        oldest_queued_seconds=0,
        queued_jobs=0,
        retry_ratio=0.0,
        stage_p95_seconds=1.0,
    )
    assert scale_down["automatic_action"] is False
    assert scale_down["action"] == "scale_down"
    assert scale_down["recommended_workers"] == 2


def test_alert_handler_and_observability_configs():
    assert extract_alert_names({"alerts": [{"labels": {"alertname": "RagQueueAge"}}]}) == [
        "RagQueueAge"
    ]
    server = HTTPServer(("127.0.0.1", 0), AlertHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            assert resp.status == 200

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/alerts",
            data=json.dumps(
                {"alerts": [{"labels": {"alertname": "RagIncompleteCoverage"}}]}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            body = json.loads(resp.read())
            assert body == {"received": 1, "alerts": ["RagIncompleteCoverage"]}

        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/alerts",
            data=b"not-json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_req, timeout=2)
        assert exc.value.code == 400
    finally:
        server.shutdown()
        server.server_close()

    prom = yaml.safe_load((DOCKER_DIR / "prometheus.yml").read_text(encoding="utf-8"))
    targets = [t for cfg in prom["scrape_configs"] for t in cfg["static_configs"][0]["targets"]]
    assert "ai:8001" in targets
    assert "document:8001" in targets

    rules = yaml.safe_load((DOCKER_DIR / "prometheus-rules.yml").read_text(encoding="utf-8"))
    alert_names = {r["alert"] for r in rules["groups"][0]["rules"]}
    assert {
        "RagQueueAge",
        "RagLeaseExpiry",
        "RagRetryStorm",
        "RagMissingArtifacts",
        "RagIncompleteCoverage",
        "RagCircuitBreakerOpen",
    } <= alert_names

    am = yaml.safe_load((DOCKER_DIR / "alertmanager.yml").read_text(encoding="utf-8"))
    assert am["receivers"][0]["webhook_configs"][0]["url"] == "http://alert-sink:8099/alerts"

    ds = yaml.safe_load((DOCKER_DIR / "grafana/datasources.yml").read_text(encoding="utf-8"))
    assert ds["datasources"][0]["url"] == "http://prometheus:9090"

    db_cfg = yaml.safe_load((DOCKER_DIR / "grafana/dashboards.yml").read_text(encoding="utf-8"))
    assert db_cfg["providers"][0]["options"]["path"] == "/var/lib/grafana/dashboards"

    dashboard = json.loads(
        (DOCKER_DIR / "grafana/dashboards/rag-runtime.json").read_text(encoding="utf-8")
    )
    assert dashboard["title"] == "Lumi RAG Runtime"
    assert len(dashboard["panels"]) >= 8
