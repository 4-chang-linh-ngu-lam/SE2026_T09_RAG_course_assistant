# Executed stress and reliability scope

Core benchmark Docker image recorded in performance-report.md, 2 CPU / 2 GiB. The measured unified service/serde hashes are recorded in each row; later worker-only and concurrent native edits are distinguished from this measurement revision. Generated independent source text, 144 DPI, per-page1M pixels. Stress overrides are explicit: 3600s timeout, 10,000 maximum calls, 250M total pixels; these are evaluation settings, not production defaults.

| Input | Service seconds | Sampled peak process-tree RSS MiB | Actual OCR calls | FDs before/after | Published token recall |
| --- | ---: | ---: | ---: | --- | ---: |
| native100 pages | 2.809 | 98.06 | 0 | 4 /4 | 1.0 |
| native500 pages | 17.468 | 157.31 | 0 | 4 /4 | 1.0 |
| native1000 pages | 27.483 | 227.74 | 0 | 4 /4 | 1.0 |
| scan100 pages | 42.036 | 139.49 | 100 | 4 /4 | 1.0 |

All four returned0. These measurements include real extraction/OCR/finalization/publication. Peak RSS includes sampled live subprocess descendants but excludes Docker-daemon-owned model containers. It is not a GPU reading. Raw records are in [benchmark-results.json](benchmark-results.json).

Page pixels are handled sequentially; images are not accumulated across the document. Native evidence and Canonical output remain proportional to document text/structure size, so memory is **not constant with page count**. The native100→1000 growth above is observed, bounded by admission/page/source limits and the worker RSS supervisor; it is not proof against arbitrary adversarial PDFs. Scan100 holds around140MiB in this small-text raster corpus. Large dense scans can require more evidence/output memory.

Additional tests exercise two concurrent workers/four jobs, actual worker RSS/deadline/cancellation, persistent failed-call budget, corrupt cache, real SIGKILL at three moments and stale-lease recovery. There were no descriptor-count increases in the34 benchmark rows; a repeated-native descriptor regression also passes. This is evidence within the executed scope, not a universal no-leak guarantee.

The local persistent Marker test is two pages/heavy concurrency1 with its separate5GiB container cap. Long-scan500/1000, real textbook books, high-resolution dense page stress, GPU concurrency and long-running soak tests are **NOT RUN**. The stress generator repeats an explicitly drawn page; it does not substitute for a naturally varied textbook. Long-document crash resume is not qualified by the two-page fault-injection test alone.

Full source/contract/evidence correctness and the conservative publication gate remain enabled during measurement. The stress run did not turn down verification or silently publish advanced low-confidence candidates to improve its numbers.
