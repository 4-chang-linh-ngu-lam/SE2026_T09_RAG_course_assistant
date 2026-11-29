# Measured performance

CPU Docker image, 2 CPU / 2 GiB limit; identical generated documents/settings, Tesseract English, 144 DPI / 1M page pixels, explicit 3600s evaluation timeout. Native/scan/scan4/mixed each have three separate-process cold and warm runs. P50 is the median; P95 uses nearest-rank (with n=3 it is simply the maximum). These are small local samples, not production capacity or latency SLAs.

Benchmark image is `sha256:060c9e3275c07c56bffa1007ed6e4fa8622587f4590244e7ff2e8155b9772a34`. These runs precede the last worker-only supervision fixes and independent concurrent native/table edits. Rows bind the measured service/serde hashes; the numbers are not a fresh performance claim for the continuously changing live worktree. Final functional regression and RAG evaluation use the later immutable image identified in snapshot.json.

The benchmark samples child process-tree RSS every 50ms. Times below are service wall time, excluding interpreter startup; raw JSON also records subprocess wall/CPU, stage timing, handle counts, code hashes and exact source-derived text checks. Core runs and model-container runs are separate. See [raw records](benchmark-results.json).

| Document | Mode | P50 s | P95 s | Maximum sampled tree RSS MiB | OCR calls across 3 runs |
| --- | --- | ---: | ---: | ---: | ---: |
| native, 1 page | cold | 0.2060 | 0.3218 | 86.7 | 0 |
| native, 1 page | warm | 0.2357 | 0.3080 | 83.9 | 0 |
| scan, 1 page | cold | 1.0613 | 1.1675 | 136.0 | 3 |
| scan, 1 page | warm | 0.3385 | 0.3899 | 96.2 | 0 |
| scan, 4 pages | cold | 3.2619 | 3.4684 | 138.5 | 12 |
| scan, 4 pages | warm | 0.5405 | 0.6086 | 91.4 | 0 |
| mixed, 2 pages | cold | 1.0068 | 1.1882 | 136.4 | 3 |
| mixed, 2 pages | warm | 0.4337 | 0.4840 | 95.4 | 0 |

Native pages have no render/OCR cache work; warming does not make native extraction faster. Scan/mixed warm runs have 100% hits among eligible stage lookups and zero OCR. Cold caching itself has overhead: four-page scan with cache takes median3.262s versus2.150s without cache. The benefit is repeat/resume work, not universal first-run speed.

## Before/after optimization evidence

An additional nine-run legacy-default comparison on the same generated native/scan/mixed PDFs measured medians0.3509s /4.5812s /4.3207s. Unified cold medians above are0.2060s /1.0613s /1.0068s; extracted-text SHA matches legacy for every comparison. This compares complete default paths, not a single isolated optimization: legacy rendering/OCR settings differ from unified. It does not justify claiming a general speedup on other books. Legacy peak memory was not separately sampled in this comparison. [Raw legacy observations](legacy-measurements.json).

**Immutable serde registry.** Profiling found 27,144 allowlist-registry rebuilds for a 100-page evidence dump. The old/new dump benchmark (three runs each) measured median2.4577s →0.0481s. Payload1,137,670bytes is byte-identical and validated roundtrip-identical. This approximately51x factor applies only to this serialization operation, not the whole engine. [Measurements](evidence/serde-benchmark.json), [profile](evidence/phase5-serde-profile.log).

**One Tesseract instance per document.** Four-page scan, no stage cache: original service snapshot initializes4 backends; current initializes1. Three-run median2.0226s →2.1498s; P95/max2.3752s →2.2098s; sampled peak RSS essentially unchanged (~136MiB). Backend-construction duplication is reduced; these samples do **not** establish a latency improvement. All independent token precision/recall checks remain1.0. The before comparison changes the service's Tesseract lifecycle while sharing current dependency/serde modules; it is not a full pre-Phase5 binary benchmark.

**One Marker model session per job.** A real two-scan-page QUALITY job measured36.7156s cold, two acquisitions, one model load (1.6643s reported load time); warm2.3172s, two render plus two acquisition hits, zero acquisitions/loads. These are single observations from the actual persistent-model integration run before final lifecycle-only fixes, not P95 or a controlled old/new two-page speedup claim. Model-container memory has a separate5GiB cap; worker self RSS is not total model RAM. Both runs are REVIEW with zero published blocks; execution success is not proof-verified extraction. [Session results](evidence/model-session.json) and raw Marker envelopes are retained.

A later controlled, uncached two-page comparison on delivery code used the same source, DPI216, 4M pixel cap, Marker image/weights and service: stateless per-acquisition containers48.8109s; per-job session29.1156s, two backend invocations and one actual model load. Each path produced two raw frame results; stripped raw text202 characters has the same SHA on both. This one before/after pair shows a local reduction of about40%, not a P95 or corpus-wide guarantee. Both paths published zero blocks, so equality of published-text hashes alone would have been vacuous; raw-text equivalence is checked separately. [Controlled model measurements](evidence/model-comparison.json).

## Resume measurements

Final actual subprocess-kill tests on two scans: resume after OCR0.5324s /0 OCR; mid-page0.7297s /1 remaining OCR; interrupted output0.4200s /0 OCR. Each resumed Canonical equals clean. These are service resume timings, not queue-failure detection or backoff SLAs. [Records](evidence/recovery-measurements.json).

## Quality and interpretation

Ground truth for these performance documents comes from explicit PDF draw commands, not OCR output. All simple native/scan/mixed runs checked published text token precision/recall1.0. This does not measure Vietnamese CER/WER, complex formula equivalence, table TEDS or a real textbook corpus. The existing multi-document RAG evaluation and exclusions are in the final report. Advanced inference and production-scale error/retry latency remain separate qualification requirements.

Reproduce from the archived Phase 5 source with `python tests/evaluate_phase5.py --output /delivery/phase5-benchmark-final --before /before/service.py` inside the core image, mounting the saved pre-Phase5 service source at `/before/service.py`. The default driver runs three repeats plus native100/500/1000 and scan100 stress. Before snapshot bytes are identified by `before-source.json`; benchmark rows include service/serde hashes. Generated benchmark artifacts/logs reside in `demo-ui/local-live/phase5-benchmark-final` locally.
