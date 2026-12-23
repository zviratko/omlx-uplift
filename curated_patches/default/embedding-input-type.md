# embedding-input-type: engineering notes

Notes for the next agent or reviewer. The code does not read this file.

Source: upstream PR jundot/omlx#6957 (ours, open).

## What it does
- `/v1/embeddings` accepts `input_type` (query / search_query, document / passage / search_document) and `prompt_name` (a named prompt from `config_sentence_transformers.json`, unknown name = 400). Other `input_type` values are ignored as before.
- Prompt source, highest first: per-model setting `embedding_query_prompt` / `embedding_document_prompt`, then the model's own `query` / `document` (or `passage`) prompt, else none.
- The prompt goes in front of each text input. For mlx-embeddings' Qwen3-VL processor it becomes the per-item `instruction` (system turn of its chat template).
- Settings are read per request (no reload) and are excluded from profiles. Classic modal: two textareas (Query Instruction, Document Instruction) for embedding models. English strings in every locale.

## Why
Instruction-trained embedders (harrier-oss-v1, Qwen3-Embedding, Nemotron Embed) lose most of their retrieval quality without the query instruction. Hosted APIs take `input_type`, and RAG clients send it. harrier-oss-v1 ships no `query` prompt (only `web_search_query`, `sts_query`, `bitext_query`), so `input_type` needs the per-model setting there: `Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: `, document empty.

## Verification (2026-12-23)
- Unit tests in the PR (resolution rules, prefix vs instruction, file read, endpoint, admin save without reload).
- Live on an M1 Max 32 GB, scratch servers from the branch and from main: no `input_type` = bit-identical vectors to main (harrier, Qwen3-VL-Embedding-2B). Harrier `input_type: query` with the setting = bit-identical to the instruction typed in by the client. Qwen3-VL `input_type: query` = cosine 1.000000 against passing the same `instruction` to the model directly.
- Retrieval numbers in the PR come from an earlier client-side prefix run (harrier mean of 10 tasks 0.697 with instruction vs 0.622 plain). Not rerun through `input_type`.

## Scope
`dev`: the diff touches web templates, JS and locale JSON that the pruned keg overlay does not hold.
