# ssd-prefix-prefetch: engineering notes

Notes for the next agent or reviewer. The code does not read this file. The patch is `ssd-prefix-prefetch.diff`, its catalog entry `ssd-prefix-prefetch.json`. Status: optional tier, linked to upstream PR jundot/omlx#5748 (branch `fix/ssd-prefix-prefetch` on the zviratko/omlx fork, commit 1364dfb4, cut from upstream 158bfe29). Installed copies that came from the vendored diff move to the PR at the next catalog sync (uplift repoints a catalog patch whose published source changed). `ssd-prefix-prefetch.diff` stays next to the manifest for uplift versions older than that repoint; it equals the PR head. Delete both when the PR merges.

## Problem
- A waiting request whose prefix lives only in the paged SSD cache is restored on the inference thread. `mx.load()` maps block files lazily, so the drive read runs inside the restore's first Metal command buffer. Every running request stops decoding for the whole read.
- On a slow cache drive (SD card, external SSD that throttles) the read takes tens of seconds. Above about 20 s macOS stops the command buffer (`kIOGPUCommandBufferCallbackErrorTimeout`) and the request fails.

## Design (v2)
- `Scheduler._should_defer_for_ssd_prefetch(request)`, called in `_schedule_waiting` right after the cache-freshness deferral. When the SSD-only part of the prefix is at least `_SSD_PREFETCH_MIN_BYTES` (256 MB), one worker thread reads the block files with plain file I/O (`PagedSSDCacheManager.warm_files`, no MLX), so the page cache holds them. The request stays in `waiting` until the read is done; the normal restore then reads from RAM.
- `Scheduler._promote_past_ssd_prefetch()`: while the head waits for its read, the first waiting request that is neither cache-freshness nor prefetch deferred moves to the head and is admitted (no head-of-line wait).
- `BlockAwarePrefixCache.ssd_prefetch_candidates()` mirrors the two lookups of `fetch_cache()` (shared prefix, then the prefix index) without acquiring blocks. `PagedSSDCacheManager.prefetch_candidates()` skips hot-cache and pending-write blocks and stops at the first block the index does not know.
- State: `_ssd_prefetches` (request id -> running read, or None once decided), cleared in `_clear_request_admission_bookkeeping` (a queued read of an aborted request is cancelled), `reset()` and `shutdown()` (sets a stop event; a running read stops at the next 8 MB chunk).

## v1 -> v2 (2026-11-28)
- Removed the `OMLX_SSD_PREFETCH` switch: upstream #4396 removed kill switches of this kind, and upstream AGENTS.md forbids new behavior-switching `OMLX_*` variables.
- Removed the 600 s timeout: after a timeout the synchronous restore re-reads the same slow drive on the inference thread, which is worse than waiting.
- Fixed the head-of-line wait (ticket 0004).
- Upstream style: state in `__init__`, no defensive try/except around the gate, tests in the existing test files (`tests/test_paged_ssd_cache.py`, `tests/test_scheduler_boundary_completion.py`).

## Composition
Verified 2026-11-28 on 158bfe29: strict `git apply` in materialize order of ctx-probe-above-native, memory-budget-admission, memory-requeue-store-budget, pool-aware-memory-pressure, ssd-prefix-prefetch v2, vlm-load-tokenizer-offloop, warm-before-ready (with and without memory-budget-admission). With memory-budget-admission its picker runs first and already skips prefetch-deferred requests; this patch's pass-by then only runs when every scanned request is deferred, and finds none.

## Measurements
- v1, laptop, SD-card cache (numbers in the catalog description): without the patch decode froze 19.9-22.2 s and 2 of 3 requests failed with the GPU watchdog error; with it the prefix read took 18.5-30.1 s in the background, decode froze 1.6-3.2 s for the restore from RAM, all 3 requests got their full cache hit.
- User report (2026-11-28, not measured): a full day of use with an SD card and with a slower external SSD that throttles; stalls subjectively reduced.
- v2, real model on a fast internal SSD (test Mac, M1 Max 32 GB, SmolLM2-360M-Instruct oQ4, 7,420-token prompt stored, then the same prefix with a new question; scratch server from the PR branch): prefetch of 28 blocks, 0.27 GB in 0.1 s (page cache still warm from the store), restore `cached=7168`. The pass-by was not exercised live: on that drive the read ended before the second request arrived.
- v1 on the same Mac read 0.3-1.8 GB in 0.1-0.2 s (log lines, 2026-11-21), so the patch costs about one scheduler step on a fast drive.
