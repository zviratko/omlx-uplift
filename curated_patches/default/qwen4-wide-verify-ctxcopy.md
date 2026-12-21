# qwen4-wide-verify-ctxcopy: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

## Source
- Since 2026-12-19: ONE vendored diff (`qwen4-wide-verify-ctxcopy.diff`) = jundot/omlx#6161 head 5bb6c008 + jundot/omlx#6663 ported onto it, on main ac72c2f8. Both PRs edit `context_copy.py`, `batch_generator.py` and `scheduler.py`, so two github_pr entries cannot both materialize (strict apply fails in either order; checked). The port is the same transform as #6663 (JSON unescape + `N|`/`N<Tab>` line numbers, at least 16 edits, second 3-gram index, tokenizer via `model._omlx_copy_tokenizer`), adapted to #6161's copy cursor (the cursor remembers which source it points into). It was live-tested on the M5 Max: Hermes-shaped tool results 211-214 -> 1674-1689 tok/s, output identical; test_mlx_lm_mtp_patch.py 401 passed.
- 2026-12-21 re-cut on main 99551651: upstream c74dada8 (jundot/omlx#6761) deleted `WINDOW_MAX_ROWS = 16` from `qwen35_moe_routed_decode.py` and imports `VERIFY_MAX_ROWS = 16` from `qwen35_moe_router.py` instead. Our wide-window dispatch in `verify_window` still applied but read the old name, so every non-row-exact verify window above 16 rows failed with `NameError` in the engine loop (the request returned no tokens). Only that one name changed (same value, same meaning: the routed row-exact window ceiling). PR #6161 head 5bb6c008 still has the old name and will hit the same error on current main. The patch gate now rejects such undefined names.
- Re-cut rule: #6161 merges -> link #6663 alone (rebased onto main by us if needed); #6663 merges -> link #6161 again once it applies on main; either PR changes -> rebuild this diff.
- Before 2026-12-19 the entry linked #6161 alone (details below).
- Upstream PR jundot/omlx#6161 (siloar, formerly adkeb). Followed as a PR link, head 5bb6c008 when re-added (2026-12-18). It applies cleanly on main 70b48f6a (0.8.7) together with nax-skinny-qmm-8bit (#6026).
- Dropped from the catalog on 2026-12-17 (98145b8, "too many problems") after three bugs. The author fixed all three in the PR on 2026-12-18:
  1. Batch depth-probe `TypeError` in the engine loop: the stale probe now only looks at timed depths (34213a6).
  2. Batched mixed-accept `ValueError: Slice indices must be integers or None` on the generic GDN verify path (affine quants): per-row `resolve(keep)` (b0db502).
  3. Single-request DFlash2 all-NaN logits (`Invalid token for decoding: 2147483647`): row_exact kept for verify up to 16 rows (34213a6, 5bb6c00). The underlying `_gqa_causal_sdpa` race at small q_len with non-row-exact B=1 is avoided, not removed; wide ContextCopy windows (more than 16 rows) still take that path.
- Retest (M5 Max 128 GB) of 5bb6c008 on main + #6026: DFlash NaN repro (abliterated oQ6h, DFlash2 block 8) 20/20 OK (was 3/10). PR suites 948 passed / 8 skipped. Bug 2 could not be retested live: the same batched oQ8e repro now fails earlier with jundot/omlx#6601 (QSA mask width mismatch, affine8-skip-last KV), with and without this PR. Reported: https://github.com/jundot/omlx/pull/6161#issuecomment-7848028968 and https://github.com/jundot/omlx/issues/6601#issuecomment-7848028416.

## Upstream risk: greedy output changes
- Windows of more than 16 rows are not row-exact, so greedy numerics change for long ContextCopy runs. DFlash/MTP blocks up to 16 rows now match main.
- The maintainer has pushed back on numeric changes before (see jundot/omlx#6162), so the PR may change or be refused.

## Harm review
- Head 5bb6c008 diff (17 files, +820/-149) scanned: no network, subprocess, file-write, env or eval code. Only Metal kernels, speculative-decode and scheduler logic.

## History: older vendored versions
- Version 1 was tested together with nax-skinny-qmm-8bit and scheduler-inflight-prefix.
- Hardware and model: M5 Max 128 GB, Qwen4-35B-A3B-abliterated-oQ6h-mtp (qwen4_moe), DFlash2 block 8 (verify = 8 rows), ContextCopy on for qwen4_moe.
- Speed, ABBA order, fans at max, temperature 0, single request (tok/s, old -> new): file edit 402 -> 1666 and 398 -> 2012, free prose 131 -> 126 (-4 %, every run), 4 parallel edits 312 -> 742 total.
- Accuracy, 200 GSM8K + 200 MMLU-Pro, thinking off, 4 parallel: old 197/185, old rerun 199/181, new 197/181. Old vs new: 384 of 400 same answers (McNemar p=0.42). Old vs old rerun: 383 of 400 (p=0.80). The difference is inside the noise floor.
- Tests on base 5872dbca + the tester's other build patches + the three patches (keg python, `OMLX_UPLIFT_NO_PATCHES=1`): 922 passed / 6 skipped (nax_skinny_qmm, qwen4 text positions, QSA decode gather, gdn_prework, mlx_lm_mtp, dflash_batched, m5_gather_qmm, verify_sdpa_split) and 857 passed / 1 skipped (inflight_prefix, vlm_mtp_chunked_prefill, scheduler, mlx_lm_mtp) on the M5 Max.
- On an M1 Max the touched suites (with the other default catalog patches stacked) gave 1185 passed, 26 skipped, 2 failed. Both failures (`test_route_takes_only_supported_9_to_48_row_calls`, `test_batched_decode_stops_at_sixteen_rows_on_nax[16-1024-mma]`) also fail on bare upstream main on M1: the route resolves to `m1_mma` there.
