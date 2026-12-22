# mistral-open-think: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: upstream PR jundot/omlx#6764 (by 0xbrianh-dev, open). Vendored because the PR head sits on main a88cac68 and its test-file hunk no longer applies to main d4d67f6c with zero fuzz. The `.diff` is `git rebase` of the PR head onto d4d67f6c; its added and removed lines are identical to the PR's. Switch the manifest to `github_pr` when the PR is rebased, and retire the entry when it merges.

## Problem
- Mistral tekken templates put the assistant turn right after `[/INST]`. `final_turn_start()` in `omlx/api/thinking.py` knew no Mistral marker, so `opened_think_end()` and `prompt_opens_thinking()` looked only at the last three prompt tokens.
- A thinking seed (partial assistant message `[THINK]` + about 125 tokens of plan) therefore was not seen as open thinking: `needs_think_prefix` stayed False, the mistral_large5 output parser started outside reasoning, dropped the model's own `[/THINK]` and sent thinking and answer together in `content`.

## Verification (2026-12-22)
- Offline with the CreeJee Concise NemoChonk Nano 95B A7B oQ4e tokenizer (`[/INST]`=4, `[THINK]`=34, `[/THINK]`=35), template rendered with `continue_final_message`: main gives `final_turn_start` None and no open think; the rebased PR gives the `[/INST]` index and open think; a closing `[/THINK]` appended is not open on either tree.
- The PR's own tests plus the thinking and scheduler think tests pass on the rebased tree.
- Our own equivalent fix (only the `[/INST]` line) was a local upload before this entry; it was replaced by this PR.
