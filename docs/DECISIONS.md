# Decisions

Owner decisions that later sessions must respect. A change is a NEW row that names
the old one.

| ID | Date | Decision | Reason |
|---|---|---|---|
| D1 | 2026-11-22 | memory-budget-admission never rejects a request itself: at `OMLX_ADMISSION_MAX_QUEUE_S` a held request is released and the vanilla admission checks decide. | Bottom line must be vanilla behavior. Asking vanilla earlier is not possible: its check only sees memory in use now, which is the blind spot the budget fixes. |
| D2 | 2026-11-22 | Commits carry no attribution footer. | Owner choice when the default footer did not match the model in use. |
| D3 | 2026-11-22 | A curated patch that has an upstream PR links it (`github_pr`); bug fixes go to the `default` tier, features and experiments to `optional`. | Catalog rule in `curated_patches/README.md`; the drift check retires a linked patch when the PR merges. |
| D6 | 2026-12-16 | A patch removed from the catalog is switched off and kept on disk (unchanged); if it is still off 14 days after its retirement, the next catalog sync deletes it. Switching it back on or adopting it keeps it. Replaces the "never deleted automatically" rule of 2026-11-02. | Owner: retired patches should not pile up on user machines, but users get a window to opt back in. |
| D5 | 2026-12-16 | Drop ctx-probe-above-native, memory-budget-admission, memory-requeue-store-budget, pool-aware-memory-pressure, vlm-load-tokenizer-offloop and warm-before-ready from the catalog, with no upstream PR. Replaces D1 and D4. | Owner: the benefit is small, upstream is unlikely to take them, and the smaller model now in use rarely reaches memory pressure. Upstream took #5542 without the budget and fixed pool pressure itself; open PR jundot/omlx#6153 changes the tokenizer copy lines. |
| D4 | 2026-11-22 | memory-budget-admission stays in the `optional` tier until the owner has run with it; then a DRAFT upstream PR. | Not yet tested per architecture (dense, sliding-window). |
