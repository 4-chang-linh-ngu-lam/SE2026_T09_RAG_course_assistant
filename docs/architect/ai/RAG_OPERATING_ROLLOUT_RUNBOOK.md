# RAG operating and rollout runbook

## Verification evidence

The final related suites passed 47 unit tests and 15 integration tests on real
PostgreSQL, RustFS and Qdrant. They include subprocess timeout termination, queue
backpressure, review, fencing, publication guards, recovery, generation-scoped
rebuild and shadow/canary/switch/contract/rollback. A separate isolated staging
smoke completed upload, publication and audit with scoped credentials before its
volumes were deleted.

Prometheus reports the RAG scrape target `up`; Grafana provisions the
`Lumi RAG Runtime` dashboard. The final API readiness check is healthy and the
reconciler reports no missing artifacts. These results cover the local/staging
implementation, not production SLO, capacity, legal retention or semantic quality.

## Local baseline

The same four-document workload (two Markdown, two two-page digital PDFs) was run
with fresh resources and cleanup:

| Workers | Wall seconds | Throughput docs/s | Coverage | Upload-to-published p95 Markdown/PDF |
|---|---:|---:|---:|---:|
| 1 | 69.70 | 0.0574 | 100% | 60.31 / 68.47 s |
| 2 | 43.61 | 0.0917 | 100% | 42.82 / 42.86 s |

Two workers reduced wall time about 37.4%, but aggregate IDP time increased under
contention. Local Compose therefore defaults to two workers only. This small synthetic
run is not an SLO, production capacity plan or semantic-quality result. Do not infer
that more workers, separate large pools, Kafka or Kubernetes are justified.

A larger run used four tenants and eight documents, including four eight-page PDFs.
Two workers completed all eight in 46.99 seconds with full coverage and no retries.
A controlled Qdrant outage then produced `QDRANT_UNAVAILABLE` on two documents; after
recovery both retried and published successfully. A separate longer outage exhausted
one document's three attempts, demonstrating that retries are bounded rather than an
availability guarantee. Recovery still needs an approved SLO and downstream capacity
review before changing attempts or worker counts.

Reproduce on disposable data with the real API stopped:

```bash
docker compose stop rag-api
docker compose --profile test run --rm rag-test \
  python -m services.rag.ingestion.loadgen \
  --documents-per-type 2 --pdf-pages 2 --workers 1
# Repeat with --workers 2, then restore the API.
docker compose up -d rag-api
```

Incomplete coverage makes the load CLI exit nonzero. Cost fields are estimates only
when the operator supplies rates.

## Metrics, alerts and traces

Start only observability dependencies after `rag-api` is healthy:

```bash
docker compose --profile observability up -d --no-deps prometheus grafana
```

Local endpoints are loopback-only: Prometheus `:9090`, Grafana `:3002`, RAG
`/metrics`, `/metrics.prom` and `/alerts` on `:8010`. Replace the local scrape token
and Grafana credentials outside local development.

Alerts cover queue age, lease reclaim, retry ratio, missing artifacts and incomplete
coverage. `services/rag/docker/alertmanager.yml` routes them through Alertmanager to
`alert-sink`; a real drill delivered both `RagIncompleteCoverage` and `RagLeaseExpiry`
through the webhook. This sink is only a local verification channel, not an on-call
integration. Replace it with the approved production receiver and credentials.
JSON stage spans include `trace_id`, `span_id`, stage, duration and outcome.
The same job ID links raw upload, IDP, canonical, corpus, artifact, Qdrant and
publication stages. Trace logs never include source text or credentials.

`ScalingAdvisor` is advisory only: high queue age can increase workers only below the
saturation guard; saturation takes precedence. Automatic action is disabled. External
controllers need representative saturation measurements before enabling automation.

## Retry and review

Use `WRITE` for retry and `ADMIN` for review. A review retries IDP after source
correction; it cannot approve incomplete content or bypass the quality gate.

```text
POST /v1/jobs/{job_id}/retry       {"indexing": false}
POST /v1/jobs/{job_id}/review      {"decision":"RETRY_IDP", "reviewed_by":"...", "reason_code":"..."}
```

Queue overflow returns `429` with `Retry-After`. Do not raise queue limits during a
retry storm without inspecting downstream saturation.

## Manual fencing

Get the exact `job_id` and current `attempt_token`, then run:

```bash
docker compose --profile ops run --rm rag-backup \
  python -m services.rag.worker.admin_cli fence \
  --job-id JOB_ID --attempt-token ATTEMPT_TOKEN \
  --reason-code INCIDENT_ID
```

The default requeues; `--fail` marks the job failed. Fencing invalidates only that
attempt and checks the publication guard before indexing/publication. It does not
promise to stop already-issued I/O and is not a hard-delete cancellation mechanism.
Delete jobs are rejected by this command.

## Staging and generation rollout

Use an isolated project, ports, volumes, buckets and scoped secrets:

```bash
export STAGING_RAG_API_READ_TOKEN='replace-with-staging-read-secret'
export STAGING_RAG_API_WRITE_TOKEN='replace-with-staging-write-secret'
export STAGING_RAG_API_ADMIN_TOKEN='replace-with-staging-admin-secret'
docker compose -f compose.yaml -f compose.staging.yaml up -d --build rag-api
```

Do not copy local/production data into staging. Use synthetic representative fixtures.
Keep the previous code artifact available through the deployment process; do not use
an ad-hoc destructive Git operation as a rollback mechanism.

Run these steps against the staging data plane with the rollout CLI in the operator
image:

1. `prepare`: build a shadow generation without changing Document publication. Supply
   `--document-id` for a small canary.
2. `parity`: compare source/shadow retrieval IDs and scores for the canary.
3. `expand`: backfill/replay all active source documents, preserving publication.
4. `parity` without a subset: require complete coverage before switch.
5. `switch --confirm-target-id`: activate only after parity and retire the source in
   the same transaction.
6. `contract`: verify the target is active and source is retired but retained. No
   generation objects are deleted automatically.
7. `rollback`: run the same coverage/parity guards and switch back to the retained
   generation. Rollback requires the current and target generation IDs explicitly.

Every command needs `--allow-test-encoder` with the current infrastructure encoder.
Production rollout requires the exact versioned encoder adapter and separate staging
validation. Freeze or replay concurrent publication during the final switch; the CLI
does not pretend that an offline backfill alone proves dual-write correctness.

## Alert response

- **Lease expiry:** inspect worker liveness and downstream stalls; do not publish from
  a stale attempt. Use fencing only with the expected token.
- **Retry storm:** inspect error taxonomy, queue age and downstream saturation before
  changing workers or queue limits.
- **Missing artifacts/incomplete coverage:** stop generation activation and follow
  `RAG_RECOVERY_SECURITY_RUNBOOK.md`; an empty retrieval result is not evidence that
  a source has no answer.
- **Rollback:** preserve both generations until the reviewed observation window and
  retention decision complete. No automatic cleanup is part of this runbook.
