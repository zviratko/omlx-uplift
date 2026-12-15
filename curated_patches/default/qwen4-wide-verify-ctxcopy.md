# qwen4-wide-verify-ctxcopy: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

## Source
- Upstream PR jundot/omlx#6161 (adkeb): "perf(qwen4): wide deferred GDN verify (M<=1024), sparse QSA rank-3, and ContextCopy cursor/B>1 turbo". Open, not reviewed by the maintainer yet.
- The PR head (726fe943) does not apply on upstream main 640b13b8: one conflict in `omlx/patches/mlx_lm_mtp/batch_generator.py`.
- The vendored diff is the PR rebased onto 640b13b8 (SYNC-1 run 58 re-rebased from 5872dbca after upstream a1a09340 moved batch_generator.py; the 3-way land kept the deleted lines byte-identical, only context shifted). Resolution: keep upstream's `state.verifies_alone = len(states) == 1` and the `depth_sizer` `continue` lines, then use the PR's condition `if state.chain and not (keep_wide_copy and state.copy_drafts):`. Apart from those three upstream context lines and hunk labels, the diff is byte-equal to the PR diff.
- Uplift fix on top of the PR (2026-12-15, not in the PR yet): the PR's `_plausible_unmeasured` skips timing draft depths that cannot win, so those depths never get a `last_seen` entry. Upstream's once-a-second stale probe `min(depths, key=self.last_seen.get)` then compares None and raises `TypeError: '<' not supported between instances of 'float' and 'NoneType'` in the engine loop; batched DFlash decoding with high acceptance (cheap, fully accepted deep drafts) hits it within seconds and fails every request in the batch. The vendored diff restricts the probe to depths with a timing and adds `test_batch_policy_stale_probe_skips_depths_never_timed` (fails on the PR code, passes with the fix). Reported on the PR with the fix and test: https://github.com/jundot/omlx/pull/6161#issuecomment-7737561684. If the author rebases the PR without this fix, keep vendoring instead of switching the source back.
- Switch the manifest source to `{"kind": "github_pr", "repo": "jundot/omlx", "pr": 6161}` when the author rebases the PR himself. If upstream main moves and the diff stops applying before that, re-rebase it.

## Upstream risk: greedy output changes
- Verify windows of 6 or more rows are not row-exact, so greedy (temperature 0) numerics change. Free prose splits from the old output after about 10 tokens.
- Edit-style outputs (file edits, 4 parallel edits) stayed byte-identical or nearly (one extra trailing blank line).
- The maintainer has pushed back on numeric changes before (see jundot/omlx#6162), so the PR may change or be refused.

## Measurements (version 1, tested together with nax-skinny-qmm-8bit and scheduler-inflight-prefix)
- Hardware and model: M5 Max 128 GB, Qwen4-35B-A3B-abliterated-oQ6h-mtp (qwen4_moe), DFlash2 block 8 (verify = 8 rows), ContextCopy on for qwen4_moe.
- Speed, ABBA order, fans at max, temperature 0, single request (tok/s, old -> new): file edit 402 -> 1666 and 398 -> 2012, free prose 131 -> 126 (-4 %, every run), 4 parallel edits 312 -> 742 total.
- Accuracy, 200 GSM8K + 200 MMLU-Pro, thinking off, 4 parallel: old 197/185, old rerun 199/181, new 197/181. Old vs new: 384 of 400 same answers (McNemar p=0.42). Old vs old rerun: 383 of 400 (p=0.80). The difference is inside the noise floor.
- Tests on base 5872dbca + the tester's other build patches + the three patches (keg python, `OMLX_UPLIFT_NO_PATCHES=1`): 922 passed / 6 skipped (nax_skinny_qmm, qwen4 text positions, QSA decode gather, gdn_prework, mlx_lm_mtp, dflash_batched, m5_gather_qmm, verify_sdpa_split) and 857 passed / 1 skipped (inflight_prefix, vlm_mtp_chunked_prefill, scheduler, mlx_lm_mtp) on the M5 Max.
- On an M1 Max the touched suites (with the other default catalog patches stacked) gave 1185 passed, 26 skipped, 2 failed. Both failures (`test_route_takes_only_supported_9_to_48_row_calls`, `test_batched_decode_stops_at_sixteen_rows_on_nax[16-1024-mma]`) also fail on bare upstream main on M1: the route resolves to `m1_mma` there.

## Harm review
- Diff read in full: no network, subprocess, file-write, env or eval code. Only Metal kernels, speculative-decode and scheduler logic.
