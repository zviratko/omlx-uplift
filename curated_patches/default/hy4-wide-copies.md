# hy4-wide-copies: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: upstream PR jundot/omlx#7302 (ours, open), head `3350b7b2f`, cut from
main `99c537307` — the PR applies to the tip with no rebase.

## What it does
- `omlx/patches/hy_v4/language.py`: `LanguageModel` gains
  `_omlx_mtp_max_verify_rows = 128`, `_omlx_mtp_wide_copy_rows = 128` and
  `_omlx_mtp_wide_after_one_window = True`, next to the `_omlx_mtp_multi_request`
  and `_omlx_mtp_independent_verify` flags it already carried. Those three are
  the same declarations Mistral Large 5 makes (256 each) and Qwen4 makes (512
  wide-copy rows).
- `omlx/patches/mlx_lm_mtp/batch_generator.py`: `_run_verify_cycle_batched`
  imports `_independent_verify` from `.fused_batch` and skips the trailing
  `_clip_to_shared_window(states)` when the model declares wide-copy rows, has
  no shared verify width and verifies each row on its own. Hy4 satisfies all
  three, so its copies keep their width.
- `tests/test_hy_v4.py`: two new tests — a wide copy rolls back to the accepted
  prefix at 16 and 128 rows, and a wide copy keeps its width beside another
  request's drafts.

## Why
`_clip_to_shared_window` clips every row to the shortest proposal in the batch,
so a 40-token verbatim copy verifies beside a request whose drafts are 3 rows
deep and comes back as 3 rows. Hy4 already verifies each row on its own cache
(`_omlx_mtp_independent_verify`), so the common width buys nothing and only
cuts the copy.

## Reach on this box
Static analysis only, no Hy4 model installed here: `model_settings.json` holds
no Hy4 entry and no `config.json` under the model dirs declares
`hy_v4_vl` or `hy_v4_flash`. The path is live for any Hy4 or Hy4-flash
checkpoint with MTP armed, and inert everywhere else.

## Verification (2026-12-30)
- Applies clean on `99c537307` (forward and reverse), py_compile on all three
  files, AST unresolved-name pass over `batch_generator.py` empty.
- `tests/test_hy_v4.py`: 71 passed + 4 skipped on the bare tip, 74 passed + 4
  skipped with the patch — the three new tests pass and nothing else moves.
- Both gate sides green: the live PR source on a pristine tip worktree
  (unpruned, 3 files ok) and the pruned overlay on the installed dev keg
  (2 files ok, `tests/test_hy_v4.py` skipped).

## Scope
`dev`: the diff lands in `omlx/patches/`, which the pruned keg overlay does not
carry as a build surface for a rebuild, and the PR owns a test file the overlay
never holds.