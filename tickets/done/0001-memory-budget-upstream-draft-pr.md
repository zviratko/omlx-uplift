# 0001 memory-budget-admission: prepare the upstream draft PR

## Request
The owner runs with memory-budget-admission first, then wants a DRAFT PR to jundot/omlx (D4).

## Done when
- Open items in `curated_patches/optional/memory-budget-admission.md` are closed or stated in the PR: per-architecture check (one dense full-attention model, one sliding-window model) comparing the DEBUG projection with the measured peak; settings keys or a stated reason for environment variables only; rebase on the current upstream tip and rerun the default suite there.
- The owner has confirmed the PR text before it is opened.

## Result
Dropped 2026-12-16 (D5): memory-budget-admission left the catalog at the owner's decision, so no upstream PR will be prepared.
