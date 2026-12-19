# qwen4-partial-continuation: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: upstream PR jundot/omlx#6661 (repointed 2026-12-19). The PR is a rewrite, not
the vendored diff: see "Upstream PR" at the end. The vendored `.diff` next to this file
stays until the PR merges, because uplift versions older than the repoint still fetch
it. Delete it, and retire this entry, when the PR merges. Sections "Fix" and
"Verification" below describe the vendored v1/v2 diff.

## Problem (found 2026-12-09: Decision bench failed on Qwen4-35B-A3B)
- The Qwen4 checkpoints ship a Python tokenizer/processor (`tokenization_qwen4.py`,
  `processing_qwen4.py`, `encoding_qwen4.py`) with a segment-based chat encoder. The
  encoder has NO `continue_final_message` support: the processor raises
  `NotImplementedError`, and the omlx compat shim
  (`omlx/patches/mlx_vlm_qwen4_exp_compat/chat.py`, added upstream in #5921 for
  qwen4_moe support) wrapped it with an `InvalidRequestError` raise: "This model
  cannot continue a partial assistant message."
- `/v1/decisions` readouts end in a partial assistant message (`Answer:` prefill,
  `is_partial=True`), so EVERY decision question on a Qwen4 model failed with that
  message. Partial chat continuations failed the same way.
- Same defect shape deepseek_v41 had; upstream fixed it there by rendering the final
  assistant turn without the closing tag (32bfc494).

## Fix
- `chat.py` `apply_chat_template`: on `continue_final_message` with a trailing
  assistant message, render everything before it WITH `add_generation_prompt=True`
  (the assistant-turn opener and think block follow the thinking kwargs), then append
  the partial content WITHOUT the turn's closing tags. The model continues from the
  prefilled text.
- `_partial_content(tokenizer, content)` renders the content through the
  checkpoint's own `Qwen4ChatEncoder._render_content` (looked up from the tokenizer's
  module): content text stays data (anti-injection preserved), list content emits
  media placeholders. Fallback for tokenizers without the encoder:
  `tokenize_segment(content, allow_special=False)`, string content only; list content
  raises the same InvalidRequestError.
- No trailing assistant message: falls through to the untouched render path.

## Verification
- Unit: `tests/test_mlx_vlm_qwen4_exp_compat.py` - the old reject test became
  `test_segment_chat_keeps_encoder_ids_and_continues_partial`; added
  `test_segment_chat_partial_without_trailing_assistant_renders_normally`,
  `test_partial_content_uses_the_checkpoint_encoder`,
  `test_partial_content_list_without_encoder_raises`. 145 passed with
  `tests/test_decisions.py` on the dev worktree.
- Live (devbox, 2026-12-09): `POST /v1/decisions` on Qwen4-35B-A3B-oQ4e-fp16-mtp
  returned a choice answer (was the raise before). Decision bench run
  `arc-choice` limit 3 completed: accuracy 1.0, 0 skipped, 9.3 s.
- Rendered continuation checked against the real checkpoint tokenizer:
  `<|im_start|>user...<|im_end|>\n<|im_start|>assistant\n<think></think>Answer:`
  (thinking off) - head + data tokens, no `<|im_end|>`, no second generation prompt.

## Open items (vendored diff era, resolved by the PR)
- Upstream PR to jundot/omlx: the fix belongs in the compat shim; jundot fixed the
  deepseek_v41 twin himself, so he may want this one upstream too.

## Rebase note (sync run 63, 2026-12-16)
- #6480 added import lines to `tests/test_mlx_vlm_qwen4_exp_compat.py` and the
  stored v1 diff drifted on that anchor. Rebased with `git apply --3way`
  (context-only drift), re-verified: 126 passed on the ported tree, 123 on the
  bare tip, identical failed sets (empty). Published as v2.
## Upstream PR jundot/omlx#6661 (2026-12-19)
- Rewritten to the upstream AGENTS.md rules instead of submitting the vendored diff
  (that diff had a private-function docstring, long comments and a call into the
  encoder's private `_render_content`).
- Shape: render the WHOLE conversation through the tokenizer, then drop the final
  assistant turn's closing `<|im_end|>\n` from the text and the token ids (count from
  `tokenizer.encode("<|im_end|>\n")`). Same approach as the DeepSeek V4 template and
  the V4.1 fix 32bfc494.
- Behaviour change against the vendored diff: with thinking ON the vendored diff put
  the prefix inside the open `<think>` of the generation prompt. The PR renders the
  final turn like a history turn, `<think></think>` + prefix, so the prefix continues
  the answer with thinking on or off. A literal `<|im_end|>` in the prefix stays data
  with the checkpoint segment tokenizer (`tokenizer-compat` turns it into the control
  token, as it does for every message; not changed).
- `continue_final_message` without a trailing assistant message renders normally.
- Tests: `test_segment_chat_keeps_encoder_ids` (renamed old reject test) and
  `test_segment_chat_continues_partial_assistant_turn`; the new test fails on main.
- Live (M5 Max, Qwen4-35B-A3B oQ4h, scratch server): `/v1/decisions` choice +
  predicate HTTP 400 on main, HTTP 200 with the PR; chat continuation with
  `partial: true` and reasoning low returned "Paris.".
- Related upstream: #6403 (other author) fixes the same error but only for text
  prefixes with thinking off.
- Gate (2026-12-19): clean on the pristine build base ac72c2f8. The keg-side gate on
  a box whose keg still carries the vendored v1/v2 fails on `chat.py` (expected: the
  old version of this patch is in that file); the next dev build from the clean base
  replaces it.
