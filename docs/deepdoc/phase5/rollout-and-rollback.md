# Local runbook, rollout and rollback

Production rollout has **not** been performed. Legacy remains default. No remote commit/push, re-index or migration was performed.

The user selected the immutable verified snapshot. Run the captured image directly for the exact regression result:

```sh
docker run --rm --memory 2g --cpus 2 sha256:7168fe79e5eff09ed47d191871800311816201ef0530ca5445bf66ef3eb42f7e python -m pytest tests colab/tests -q -p no:cacheprovider
```

For source review/rebuild, extract `evidence/verified-source.zip` and check snapshot.json/after-source.json first. Building the current live worktree includes independent edits made after capture and is a different revision; the mutable `lumi-rag-phase5:local` tag is not the evidence identity.

## Local opt-in

From `services/rag`, use the existing compatible runtime environment (core native dependencies plus Tesseract/Poppler; `Dockerfile.phase5` adds Pandoc/antiword for existing document readers):

```sh
python -m idp.runtime.worker --queue-dir /data/queue --work-root /data/work \
  --allowed-input-root /data/inputs --once
```

Enqueue a JSON file with `--enqueue /data/job.json`. Example:

```json
{"schema_version":1,"job_id":"local-native-1","pdf_path":"/data/inputs/book.pdf","execution_profile":"HYBRID","requested_canonical_version":2,"language":"vie+eng"}
```

Use dedicated local input/queue/work directories. QUALITY requires `lumi-rag-marker:phase4` and its warmed model volumes on the same accessible Docker daemon; do not mount the Docker socket into an untrusted job container. The core Phase5 image intentionally does not contain advanced model packages. Windows local child execution was tested separately; Colab notebooks retain their prior entrypoints and are not automatically migrated to this worker.

## Shadow

Set `pdf_engine` to `shadow` on an opted-in request. The existing service returns the legacy Canonical v1 result and writes the unified shadow comparison separately. Tests check output isolation. Shadow outputs must not be indexed as production canonicals. `pdf_engine=unified` is explicit and uses the requested canonical version.

## Rollback rehearsal

The runtime worker uses Unified for PDF. Rollback requires restoring the corresponding source and image revision. Stop claiming new jobs and drain active jobs before switching revisions. Keep the input, cache, output and registry for diagnosis.

## Candidate gates before enablement

- Re-run full regression, source/golden integrity and real-backend checks in the deployment environment.
- Approve production corpus evaluation (Vietnamese books, complex tables/formulas, scans) and current Phase4 gaps.
- Size worker/container concurrency from measured P95 RSS and available memory; qualify GPU scheduling separately if introduced.
- Verify allowed roots, artifact storage/access controls, mount semantics and daemon cleanup.
- Start shadow with separate artifacts; compare evidence/publication/RAG results, then decide a bounded opt-in cohort.
- Check failure/retry/review and cache-invalid rates; rehearse draining and rollback.

These are acceptance steps, not authorization to enable production. Original PDF code and Parser are retained. Source-hash regression protects them; no legacy deletion or blanket deduplication was done.
