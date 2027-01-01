# hy4-wide-copies: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: vendored as a `file` seed at `curated_patches/default/hy4-wide-copies.diff`,
cut from main `5b325bf30`. Upstream PR jundot/omlx#7302 (ours) MERGED as
`a59dd0b3` on 2027-01-01, but the maintainer took the batch-clipping half out
of it ("a short request next to two rewrites finished about 44% later on an
M5 Max and 97% later on an M2 Max in my synthetic timing"), so the PR head no
longer carries what this patch adds and the source kind switched from
`github_pr` to `file` in the same commit.

## What it does
- `omlx/patches/mlx_lm_mtp/batch_generator.py`: `_run_verify_cycle_batched`
  imports `_independent_verify` from `.fused_batch` and skips the trailing
  `_clip_to_shared_window(states)` when the model declares wide-copy rows, has
  no shared verify width and verifies each row on its own. Hy4 satisfies all
  three, so its copies keep their width.
- `tests/test_hy_v4.py`: one new test — a wide copy keeps its width beside
  another request's drafts.

The three Hy4 declarations (`_omlx_mtp_max_verify_rows = 128`,
`_omlx_mtp_wide_copy_rows = 128`, `_omlx_mtp_wide_after_one_window = True` in
`omlx/patches/hy_v4/language.py`) and the rollback test are UPSTREAM now and
are deliberately not in this diff.

## Why
`_clip_to_shared_window` clips every row to the shortest proposal in the batch,
so a 40-token verbatim copy verifies beside a request whose drafts are 3 rows
deep and comes back as 3 rows. Hy4 already verifies each row on its own cache
(`_omlx_mtp_independent_verify`), so the common width buys nothing and only
cuts the copy.

The tradeoff the maintainer measured and we still carry: requests verify one
after another, so other requests wait while a wide window is verified.

## Reach on this box
Static analysis only, no Hy4 model installed here: `model_settings.json` holds
no Hy4 entry and no `config.json` under the model dirs declares
`hy_v4_vl` or `hy_v4_flash`. The path is live for any Hy4 or Hy4-flash
checkpoint with MTP armed, and inert everywhere else.

## Verification (SYNC-1 run 94, 2027-01-01)
- Three-way rebase onto `5b325bf30` in a detached worktree: `language.py`
  resolved to an empty diff (already upstream), `batch_generator.py` clean,
  `tests/test_hy_v4.py` conflicted on the rollback test and resolved to
  upstream's version. `git status --short` empty before the diff was cut, and
  `git apply -R --check` of the new diff passes in that worktree.
- py_compile on both touched files.
- `tests/test_hy_v4.py`: 72 passed + 4 skipped on the bare tip, 73 passed + 4
  skipped with the patch — the new test passes and nothing else moves.

## Scope
`dev`: the diff lands in `omlx/patches/`, which the pruned keg overlay does not
carry as a build surface for a rebuild, and the patch owns a test file the
overlay never holds.
