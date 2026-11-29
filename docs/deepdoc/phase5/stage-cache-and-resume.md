# Stage cache and resume

`idp/runtime/cache.py` stores checksummed JSON envelopes and constructor-validated evidence serde. There is no pickle, serialized native engine, PDF handle, private finalize context, or forged completion marker.

## Cached stages

| Stage | Identity | Validation on reuse |
| --- | --- | --- |
| render | Source SHA/page/geometry/rotation, DPI/pixel cap, PDFium/Pillow/Python/platform, font inventory, explicit render revision, cache/contract implementation version | Typed ImageFrame, source/page/geometry, output image SHA |
| ocr_acquire | Source/page, rendered frame, acquisition request and target, backend config, producer/package/image/model weight identity | Typed AcquisitionResult, request frame/config/producer, raw artifact SHA; restores immutable raw bytes if absent |

Mutable/unknown model identity disables acquisition caching. QUALITY probes actual cached model packages/weight hashes; after inference the stored identity is rebound to actual producer metadata. A warm hit still validates identity and can start a lightweight fingerprint probe; it does not load the inference model.

Canonical version and publication-policy changes re-run verification/projection without repeating compatible acquisition. OCR config or model identity changes invalidate acquisition. Render settings invalidate render and dependent acquisition. Source changes invalidate both. Default system/user font inventories are hashed; for custom fontconfig includes or renderer changes outside that inventory set `DEEPDOC_RENDER_REVISION` to a new value. Cache code changes invalidate entries conservatively.

## Durability and concurrency

Writes use unique temporary files in the same directory, flush/fsync, replace, and directory fsync on POSIX. SQLite WAL coordinates short commits and persistent per-job attempted-backend budgets. SQLite connections are explicitly closed. Initialization uses a file lease; the first validated committed stage result wins. A corrupt envelope is a miss, never trusted as a completed stage. Raw artifacts are content-addressed and SHA-validated.

Duplicate acquisition computation is possible if two different jobs miss the same key simultaneously. This is idempotent checkpoint admission, **not distributed exactly-once inference**. Shared roots must support the documented local-filesystem SQLite and OS-lock semantics; network filesystems/Drive are not qualified for multi-worker coordination.

Native extraction, finalization, policy projection and final output are recomputed on resume. This avoids persisting unsafe private native contexts and ensures changed policy is applied. The expensive validated render/OCR stages are reused. Pixels reserved by ResourceLedger remain conservative on cache hits; its pixel count is a budget, not a measured allocation counter.

Actual subprocess-kill tests cover interruption between pages, after acquisition, and during canonical output writing. Each checks resumed output equals clean output and verifies skipped OCR calls. Partial uncommitted output is not read as a cache checkpoint. Existing review/correction contracts remain in their owning modules; this phase introduces no new correction journal.

Cache files and raw artifacts contain document data. Structured events do not. Place cache/results under the same access controls as the inputs. No new retention or automatic deletion policy was introduced.
