# ml5-gdp-conv-state-copy: engineering notes

Notes for the next agent or reviewer. The code does not read this file. Upstream PR:
https://github.com/jundot/omlx/pull/6605 (branch fix/ml5-gdp-conv-state-view, commit
757dcf29, base 59603830). The manifest links the PR; the vendored `.diff` stays for older
uplift versions until the PR merges, then delete it and retire the entry.

## Problem
- `omlx/patches/mistral_large5/gdp.py` `MistralGDPAttention.__call__` stored the conv
  state as `cache[0] = conv_input[:, -n_keep:, :]`. In MLX that slice is a view: the
  3 kept rows keep the whole `conv_input` buffer alive (prefill chunk 2048 + 3 rows x
  conv_dim 16896 x bf16 = 69 MB per layer on NemoChonk Nano).
- The live cache replaces the view on the next chunk, so a single request hides it.
  The scheduler's in-memory prefill boundary snapshots (one per 2048-token block) keep
  the old views: 32 GDP layers x 69 MB = about 2.2 GB per snapshot, about 1 MB per
  prompt token, held until the request ends.
- Snapshots stay in memory only when the SSD cache tier is off (`hot_cache_only`,
  which also turns off `gdn_ssd_split`). With the SSD tier on they are serialized to
  disk and the views are dropped, so that setup never showed it.

## Fix
- `cache[0] = mx.contiguous(conv_input[:, -n_keep:, :])`, the same call the upstream
  Qwen3.5/Qwen3-Next GDN code uses. `conv_input` is still lazy at that point, so
  `mx.contiguous` materializes the 3 rows into their own buffer. Measured in isolation:
  on an already evaluated parent `mx.contiguous` returns the view, on a lazy parent it
  copies.
- Regression test `test_gdp_prefill_conv_state_does_not_hold_the_chunk`: a 4096-token
  prefill through the real layer, then dropping `cache[0]` must free exactly the state
  bytes (`mx.synchronize()` first, because buffer release waits for the command buffer).
  Without the fix it frees the whole chunk (5.78 MB in the tiny config).

## Measurements (M5 Max 128 GB, NemoChonk-Nano-95B-A7B-Uncensored-oQ4e-mtp, cold unique prompts)
| prompt | hot cache only, before | hot cache only, after | SSD tier on |
|---|---|---|---|
| 10k | +10.6 GB | (load run) | +4.3 GB |
| 20k | +21.6 GB | +4.4 GB | +4.5 GB |
| 30k | +29.1 GB (guard) | +4.1 GB | +4.4 GB |
| 40k | +30.2 GB (throttled) | +4.4 GB | +4.6 GB |
| 100k | not reached | +4.7 GB, 36 s, 0 chunk shrinks | |
| 185k | throttled to 32-token chunks, aborted at hard pressure after 6 min | | 66-72 GB total |
"after" = keg hot-patched with this one line, everything else equal.

## Scope
- `dev` for now: on the box where this was written the running omlx-dev keg still
  carried a rebased jundot/omlx#6590, which re-indents the same line, so the keg-side
  gate refused it (the clean build base gates green). Widening to `both` later is
  allowed by the catalog rules (widen-only).

## Not changed
- The masked path (`cache.lengths` set) already builds a new array with
  `mx.take_along_axis`.
- The open verify-path PR jundot/omlx#6590 adds its own `cache[0] = conv_input[:, -3:, :]`
  for 2-4 row verify windows; those are not boundary snapshots, so it is out of scope.
