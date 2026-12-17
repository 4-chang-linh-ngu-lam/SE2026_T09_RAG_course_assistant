# RAG Operating and Blue/Green Rollout Runbook (Lumi AI + Document Services)

> **Scope:** Operational procedures for Lumi's split microservices architecture (`services/ai`, `services/document`, and shared library `services/rag`) per ADR-001 and ADR-002. Telemetry never includes `user_id`, `class_id`, `school_id`, raw source text, or secrets.

---

## 1. Architecture Boundaries in Operations

- **Document Service (`services/document` & `document-worker`):** owns `document.*` PostgreSQL schema, `lumi-documents` S3 bucket (`rustfs-document` in Compose), IDP extraction, canonical projection, and outbox relay (`document.version.published`, `document.grant.changed`, `document.deleted`).
- **AI Service (`services/ai` & `ai-worker`):** owns `ai.*` PostgreSQL schema, `lumi-ai-index` S3 bucket (`rustfs-ai` in Compose), Qdrant per-generation collections (`lumi_<gen_hex>`), `redis-cache`, `redis-quota`, online Tutor/Quiz runtime, and asynchronous indexing workers.
- **No cross-service DB or bucket access:** `services/document` never queries `ai.*` or `lumi-ai-index`; `services/ai` never queries `document.*` or `lumi-documents`.

---

## 2. Observability Stack (`compose.observability.yaml`)

Start Prometheus, Grafana, Alertmanager, and the local verification `alert-sink` alongside the full stack:

```bash
docker compose -f compose.yaml -f compose.full.yaml -f compose.observability.yaml up -d
```

Validate stack syntax before startup:

```bash
docker compose -f compose.yaml -f compose.full.yaml -f compose.observability.yaml config --quiet
```

### Internal Scrape & Alert Endpoints

| Service | Endpoint | Auth Header | Format |
|---|---|---|---|
| `ai` | `GET /metrics.prom` | `X-Service-Key: <AI_INTERNAL_SERVICE_SECRET>` | Prometheus 0.0.4 |
| `ai` | `GET /alerts` | `X-Service-Key: <AI_INTERNAL_SERVICE_SECRET>` | JSON alerts + advisory |
| `document` | `GET /metrics.prom` | `X-Service-Key: <INTERNAL_SERVICE_SECRET>` | Prometheus 0.0.4 |

Local loopback UIs (local development only — replace tokens and Grafana passwords outside `local_dev`):

- Prometheus: `http://127.0.0.1:9090`
- Grafana (`Lumi RAG Runtime` dashboard): `http://127.0.0.1:3002`
- Alertmanager: `http://127.0.0.1:9093`

### Alert Rules (`services/rag/docker/prometheus-rules.yml`)

| Alert | Expression | Severity | Meaning |
|---|---|---|---|
| `RagQueueAge` | `rag_oldest_queued_seconds > 300` | `warning` | Oldest queued index build waits > 5 minutes |
| `RagLeaseExpiry` | `increase(rag_worker_events_total{event="lease_reclaimed"}[5m]) > 0` | `warning` | Indexing leases expired and were reclaimed |
| `RagRetryStorm` | `rag_retry_ratio > 0.2` | `warning` | Indexing failure retries exceed 20% |
| `RagMissingArtifacts` | `rag_missing_artifacts > 0` | `critical` | Referenced S3 bundle manifest missing |
| `RagIncompleteCoverage` | `rag_index_coverage < 1` | `critical` | Active generation has non-verified failures |
| `RagCircuitBreakerOpen` | `rag_circuit_breaker_open > 0` | `critical` | Upstream LLM/embedding/reranker circuit open |

### Advisory-Only Scaling Policy (`ScalingAdvisor`)

`GET /alerts` includes `scaling_advisory` computed by `rag.worker.scaling_advisor.ScalingAdvisor`:

- `automatic_action` is always `false`; human operators or approved controllers decide before scaling `ai-worker`.
- **Saturation overrides queue age:** when `retry_ratio >= 0.15`, `stage_p95_seconds >= 60`, or critical/saturation alerts are active, `action` is `hold_saturated` even if queue age is high.

---

## 3. Blue/Green Generation Rollout (`G1 -> G2`)

Do **not** mutate `configuration`, embedding model, `CHUNKING_VERSION`, or `PROJECTION_VERSION` in place on the `ACTIVE` generation. Follow the 5 Blue/Green steps using `app.modules.indexing.rollout_cli`:

1. **Inspect current state:**

```bash
docker compose -f compose.yaml -f compose.full.yaml exec ai \
  python -m app.modules.indexing.rollout_cli status
```

2. **Prepare new `BUILDING` generation (`G2`):**

```bash
docker compose -f compose.yaml -f compose.full.yaml exec ai \
  python -m app.modules.indexing.rollout_cli prepare --name G2-bge-m3-v2 --config-json '{"embedding":"baai/bge-m3"}'
```

3. **Expand & Verify (`lumi_<G2>` + `ai/corpora/<G2>/...`):** index all active document versions into `G2` and inspect progress with `status --generation-id <G2_UUID>`. All expected `(document_version_id, canonical_sha256, indexing_identity_hash)` tuples must reach `VERIFIED`.

4. **Quality / Parity Gate & Atomic Switch:** supply `--expected-file` (all expected version keys) and `--parity-file` (must have `"passed": true` and meet `--min-parity`):

```bash
docker compose -f compose.yaml -f compose.full.yaml exec ai \
  python -m app.modules.indexing.rollout_cli activate \
  --generation-id <G2_UUID> \
  --retire-generation-id <G1_UUID> \
  --expected-file /tmp/expected_keys.json \
  --parity-file /tmp/parity_report.json \
  --min-parity 0.8
```

5. **Zero-Rebuild Rollback (if regression detected):** atomically reactivates `<G1_UUID>` inside one PostgreSQL transaction while `RETIRED` S3 objects and Qdrant `lumi_<G1>` remain retained throughout the ≥24h grace window:

```bash
docker compose -f compose.yaml -f compose.full.yaml exec ai \
  python -m app.modules.indexing.rollout_cli rollback --generation-id <G1_UUID>
```

6. **Contract (only after ≥24h grace window has elapsed):**

```bash
# Dry-run first:
python -m app.modules.indexing.rollout_cli contract --generation-id <G1_UUID> --grace-seconds 86400
# Apply when verified safe:
python -m app.modules.indexing.rollout_cli contract --generation-id <G1_UUID> --grace-seconds 86400 --apply
```

---

## 4. Service-Isolated Reconciliation (Dry-Run First)

Both reconcilers default to **dry-run** and enforce **2 passes + 24h (`86400s`) grace period** + pre-delete DB re-checks.

### Document Service Reconciler (`lumi-documents` <-> `document.*`)

```bash
docker compose -f compose.yaml -f compose.full.yaml exec document \
  python -m app.modules.versions.reconcile --state-file /tmp/doc_reconcile.json

# Pass 2+ after grace window with explicit apply:
docker compose -f compose.yaml -f compose.full.yaml exec document \
  python -m app.modules.versions.reconcile --state-file /tmp/doc_reconcile.json --apply
```

### AI Service Reconciler (`lumi-ai-index` + Qdrant `lumi_*` <-> `ai.*`)

```bash
docker compose -f compose.yaml -f compose.full.yaml exec ai-worker \
  python -m app.modules.indexing.reconcile --state-file /var/lib/lumi-ai-index/.reconcile_state.json

# Pass 2+ after grace window with explicit apply:
docker compose -f compose.yaml -f compose.full.yaml exec ai-worker \
  python -m app.modules.indexing.reconcile --state-file /var/lib/lumi-ai-index/.reconcile_state.json --apply
```

Any non-empty `missing_artifacts` exits with code `1` so alerts/operators halt destructive cleanup and trigger recovery or rebuild from Document Canonical storage.
