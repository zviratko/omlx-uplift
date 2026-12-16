# qwen4-partial-continuation: engineering notes

Notes for the next agent or reviewer. The code does not read this file. No upstream PR
exists yet; the diff is vendored. Candidate for an upstream PR to jundot/omlx (ask the
owner first).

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

## Open items
- Upstream PR to jundot/omlx: the fix belongs in the compat shim; jundot fixed the
  deepseek_v41 twin himself, so he may want this one upstream too.

## Rebase note (sync run 63, 2026-12-16)
- #6480 added import lines to `tests/test_mlx_vlm_qwen4_exp_compat.py` and the
  stored v1 diff drifted on that anchor. Rebased with `git apply --3way`
  (context-only drift), re-verified: 126 passed on the ported tree, 123 on the
  bare tip, identical failed sets (empty). Published as v2.