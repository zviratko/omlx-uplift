/* SYNC-1 fire 2026-10-22: upstream #4758 added the DeepSeek V4.1
   'Keep original Engram tables' (preserve_ngram_table) switch to the classic
   quantizer. The uplift port (uplift_modelsops.js) must mirror the same
   shape: switch visible for deepseek_v41 sources only, the flag gated by
   model type in BOTH the estimate params and the start payload, and a toggle
   re-arms the estimate. Pinned by source shape — the panel's payload code
   has no vm harness and the server accepts defaults either way, so a silent
   future drop is exactly what this test is for.

   SYNC-1 run 55 (upstream a86dcbe5 #6105): classic widened the switch to the
   three model types that carry an n-gram/PLE table and swaps the label pair
   for non-DeepSeek sources. The pins moved to the new shape; the gate-slot
   and toggle contracts from WIDE-QA stay. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(
    path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_modelsops.js'),
    'utf8');

test('quantizer carries the Engram-tables switch', () => {
    assert.match(src, /Keep original Engram tables/,
        'checkbox row label must match the classic EN value');
});

test('the n-gram table set mirrors classic oqSelectedModelHasNgramTable', () => {
    // run 55 listed the three table-carrying types; SYNC-1 run 94 (upstream
    // 6f9defff #7385) added agnes_pro, which runs on the Qwen4-Exp path and
    // carries a PLE table; SYNC-1 run 96 (upstream c0376fef5 #7449/#7459)
    // added agnes_moe on the Qwen4-MoE path. classic's list is the authority.
    assert.match(src,
        /const NGRAM_TABLE_TYPES = new Set\(\['deepseek_v41', 'qwen4_exp', 'qwen4_moe',\s*'agnes_pro', 'agnes_moe'\]\);/,
        'the five table-carrying types must be listed exactly (run 55, run 94, run 96)');
});

test('estimate params send preserve_ngram_table gated by model type', () => {
    assert.match(
        src,
        /preserve_ngram_table:\s*NGRAM_TABLE_TYPES\.has\(m\.model_type\) && cbNgram\.checked\s*\?\s*'true'\s*:\s*'false'/,
        'GET /oq/estimate param must be the type-gated true/false string');
});

test('start payload sends preserve_ngram_table gated by model type', () => {
    assert.match(
        src,
        /preserve_ngram_table:\s*NGRAM_TABLE_TYPES\.has\(m\.model_type\) && cbNgram\.checked\b(?!\s*\?)/,
        'POST /oq/start body must carry the type-gated boolean');
});

test('row gates off for table-less sources and the switch resets', () => {
    // WIDE-QA 2026-11-01: the fold moved from display:none (which re-stacked
    // the whole grid when a model was picked) to a gated slot: dimmed and
    // disabled in place, reason in the hint line. Gate OFF + stale-check
    // clear is the same contract, pinned on the run-55 set-gated shape.
    assert.match(
        src,
        /const isNgram = !!\(m && NGRAM_TABLE_TYPES\.has\(m\.model_type\)\);/,
        'updateConditional must gate the row by the table-type set');
    assert.match(
        src,
        /qzGate\(rowNgram, isNgram,[\s\S]{0,260}?\);\s*if \(!isNgram\) cbNgram\.checked = false;/,
        'the gate must dim the row and clear a stale check');
    assert.doesNotMatch(src, /rowNgram\.hidden/,
        'negative pin: the Engram row must never go back to hidden (reflow)');
});

test('row swaps the PLE label pair for non-deepseek_v41 tables (run 55)', () => {
    assert.match(src,
        /C\.tf\('models\.oq\.preserve_ngram_qwen4', 'Keep original PLE table'\)/,
        'non-DeepSeek sources ride classic preserve_ngram_qwen4 (EN fallback byte-equal)');
    assert.match(src,
        /C\.tf\('uplift\.mo\.keep_ngram', 'Keep original Engram tables'\)/,
        'DeepSeek sources use the overlay key (classic leaves it English in most locales)');
});

test('toggling the switch re-arms the estimate (classic x-effect parity)', () => {
    assert.match(src, /cbNgram\.onchange = refreshEst;/,
        'estimate must refresh when the switch flips, like the classic page');
});
