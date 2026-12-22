# assistant-prefill: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: upstream PR jundot/omlx#6858 (ours, open).

## What it does
- `ModelSettings.assistant_prefill` (string, empty = off), in `UNIVERSAL_PROFILE_FIELDS`, so an exposed profile id carries its own prefill.
- `append_assistant_prefill()` in `omlx/api/utils.py` appends `{"role": "assistant", "content": prefill, "partial": true}` unless the request already ends on an assistant message. Called before `detect_and_strip_partial()` in `_extract_chat_messages` (chat completions and its tokenize path) and in the Anthropic prompt builder (messages and count_tokens).
- Admin PUT keeps whitespace verbatim; empty clears. Classic modal textarea next to Guided Grammar, 12 locales (11 machine translated). The uplift model editor shows its own field only when the live server schema has the key.

## Why
OpenViking memory extraction cannot send a partial assistant message. A seed at the start of a reasoning model's thinking keeps it on task. Measurements: handoff 2026-12-22 viking-seed-measurements (private data stays off the repo).

## Verification (2026-12-22)
- Unit tests in the PR. Live on an M1 Max 32 GB with MiniCPM5-2B 8-bit: chat completions streamed and non-streamed and /v1/messages continued the prefill, thinking went to reasoning_content, the prefill text never came back.

## Scope
`dev`: the diff touches web templates, JS and locale JSON that the pruned keg overlay does not hold.
