/* SYNC-1 run 46 (2026-12-03) pins.
   Upstream 95c0d58f #5844 (experimental Transformers engine on PyTorch MPS)
   and 364dfd7d #5851 (bench refuses a cluster deployment up front - that
   refusal was removed by ae961517 #6012 in SYNC-1 run 94).
   The GS_MAP fields are also covered by the globalspec gate; these pins hold
   the mmeditor row shapes the gate cannot see. The bench_engine behaviour pin
   lives in tests/test_repl1_bench_engine.py (pytest lane). */
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { editorSource } = require('./static-src.cjs');

const MM = editorSource();
const GSPEC = require(
    path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_gspec.js'));

test('GS_MAP carries the two Transformers engine switches under integrations',
    () => {
        assert.deepStrictEqual(GSPEC.GS_MAP.transformers_engine_enabled,
            ['integrations', 'transformers_engine_enabled']);
        assert.deepStrictEqual(GSPEC.GS_MAP.latest_transformers_enabled,
            ['integrations', 'latest_transformers_enabled']);
    });

test('engine select lists EVERY candidate with classic\'s label: reason', () => {
    // classic MO:1015: engine.compatible ? label : `${label}: ${reason}`
    assert.match(MM, /label: e\.compatible \? e\.label : \(e\.label \+ ': ' \+ e\.reason\)/);
    // classic :disabled="!engine.compatible" — mirrored per option
    assert.match(MM, /if \(e && !e\.compatible\) el\.disabled = true/);
    // the retired uplift-only shapes stay dead (the filter that hid
    // incompatible options, and its invented suffix)
    assert.doesNotMatch(MM, /eeList\.filter\(e => e\.compatible/);
    assert.doesNotMatch(MM, / — unavailable/);
});

test('engine row hints through classic\'s select-hint key', () => {
    assert.match(MM, /C\.tf\('modal\.model_settings\.external_engine_select_hint'/);
    // the old hardcoded English (and the reason-as-hint fallback) are gone
    assert.doesNotMatch(MM, /Run this model inside another installed engine/);
    assert.doesNotMatch(MM, /No external engine available/);
    // GGUF keeps its own classic key (UP-18 (3))
    assert.match(MM, /C\.tf\('modal\.model_settings\.external_engine_gguf'/);
});

test('engine row paints classic\'s amber note and reason lines', () => {
    // externalEngineNote(): selected compatible engine's note, live on change
    assert.match(MM, /function eeSyncNote/);
    assert.match(MM, /sel && sel\.compatible \? \(sel\.note \|\| ''\)/);
    // externalEngineReason(): only when NOTHING is compatible, classic's
    // per-engine join shape
    assert.match(MM, /if \(!eeList\.some\(e => e\.compatible\)\)/);
    assert.match(MM, /eeList\.length > 1\s*\n?\s*\? \(e\.label \+ ': ' \+ e\.reason\)/);
    // onChange keeps BOTH halves: seBind's if/else would otherwise drop the
    // gate refresh the row used to get by default
    assert.match(MM, /onChange: \(\) => \{[\s\S]{0,200}eeSyncNote\(\);[\s\S]{0,200}seRefreshGates/);
});
