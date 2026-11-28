# 0004 ssd-prefix-prefetch: upstream PR

## Request
The patch is measured (it also prevents a Metal GPU-watchdog failure on drives that need more than ~20 s for the restore read). Standalone it still holds ALL waiting requests while a prefetch runs (head-of-line); memory-budget-admission's backfill removes that only when both patches are active.

## Done when
- The head-of-line wait is fixed inside the patch itself (skip only the deferred request in the admission loop), tested, and the PR text is confirmed by the owner.

## Result
Done 2026-11-28. PR https://github.com/jundot/omlx/pull/5748 (branch `fix/ssd-prefix-prefetch` on the fork, commit 1364dfb4, base upstream 158bfe29). The owner wrote the TL;DR and ticked the checklist; it is open for review.
- Head-of-line wait fixed inside the patch (v2): while one request waits for its SSD read, the next waiting request that is not deferred is admitted. Rig test in `tests/test_scheduler_boundary_completion.py`; removing the hook or the pass-by makes it fail.
- `OMLX_SSD_PREFETCH` and the 600 s timeout removed (owner decision; upstream #4396 removed such switches, AGENTS.md forbids new ones).
- Upstream default suite on the branch: the 11 failures are the same 11 as on plain 158bfe29.
- Real model on a fast internal SSD (SmolLM2-360M oQ4, 7,420-token prompt): prefetch of 0.27 GB in 0.1 s, restore cached=7168.
- Not verified: this revision on a slow drive (the SD-card numbers are from v1).
- The catalog links the PR; installed copies repoint to it at the next sync (catalog repoint, same day). The vendored diff stays for older uplift versions; retire both when the PR merges.
