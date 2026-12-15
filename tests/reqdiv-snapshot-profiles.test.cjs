/* REQ-DIV: modelspec.eqBase - the '(= base)' tag on profile rows.

   A profile is a SNAPSHOT of the base at save time. The server merges
   profile.settings over base.settings per request, so a stored value that
   EQUALS the base's effective value (stored base value, else the
   server-reported fallback) behaves like inheritance today; the editor tags
   that row '(= base)'. Values that differ are expected (that is what
   profiles are for, owner 2026-12-15): there is no request-divergence
   warning, and requestDiff was removed with it. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const S = require('../omlx_uplift/static/modelspec.js');

const GS = { sampling: { temperature: 1.0, top_p: 0.95, top_k: 0,
                         repetition_penalty: 1.0, max_tokens: 32768,
                         max_context_window: 65536 },
             idle_timeout: { idle_timeout_seconds: null } };
const MODEL = { model_context_length: 131072, thinking_default: true };

test('stored value equal to the stored base value is (= base)', () => {
    assert.ok(S.eqBase(1, 1, 'temperature', MODEL, GS), '1 stored vs 1');
    assert.ok(!S.eqBase(0.7, 1, 'temperature', MODEL, GS), '0.7 vs base 1');
});

test('base unset: compare against the reported fallback, else claim nothing', () => {
    assert.ok(S.eqBase(1.0, null, 'top_k', MODEL,
        { sampling: Object.assign({}, GS.sampling, { top_k: 1 }) }), 'stored vs fallback');
    assert.ok(!S.eqBase(1.5, null, 'presence_penalty', MODEL, GS),
        'no reported fallback for presence_penalty: never claims equality');
});

test('a value the profile does not store is never tagged', () => {
    assert.ok(!S.eqBase(null, 1, 'temperature', MODEL, GS));
    assert.ok(!S.eqBase(undefined, 1, 'temperature', MODEL, GS));
});

test('the request-divergence warning and its helper are gone', () => {
    assert.strictEqual(S.requestDiff, undefined);
    assert.ok(Array.isArray(S.REQUEST_DIFF_KEYS) && S.REQUEST_DIFF_KEYS.includes('temperature'),
        'the key list stays: it decides which rows can carry the (= base) tag');
});

test('editor: no request-divergence banner, the APPLY BASE EDITS line stays', () => {
    const fs = require('node:fs'), path = require('node:path');
    const dv = fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static',
        'uplift_mmeditor_divergence.js'), 'utf8');
    assert.doesNotMatch(dv, /request_divergence|renderReqDivergenceBanner|reqDivergence/);
    assert.match(dv, /function renderApplyEditsLine\(\) \{/);
    // shown only when the runtime banner (which carries the same button) is not
    assert.match(dv, /const apply = \(MM_DATA\.divergence \|\| \[\]\)\.length \? null : seDivergenceEditApplyBtn\(panel\);/);
    assert.match(dv, /renderDivergenceBanner\(\);\s*renderApplyEditsLine\(\);/);
});
