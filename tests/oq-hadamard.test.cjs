/* oQ precision select (oQ / oQe / oQh) and the oQh CUDA search helpers in
the uplift quantizer form, mirroring classic dashboard.js (oqPrecision,
oqLevelLabel, oqSelectedModelSupportsOqh, oqApplyPrecisionSupport,
oqLoadSearchHelpers, startOQQuantization payload). The hand-built form has
no vm harness (the panel posts a literal body built from DOM controls), so
these are source-shape pins. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(
    path.join(__dirname, '..', 'omlx_uplift', 'static', 'uplift_modelsops.js'),
    'utf8');

test('the DTO gate mirrors classic oqSelectedModelSupportsOqh', () => {
    assert.match(src,
        /function oqhSupported\(m, level\) \{\s*if \(!m \|\| !m\.oqh_supported\) return false;\s*return m\.oqh_max_level == null \|\| level < m\.oqh_max_level;/,
        'support = oqh_supported AND (no cap OR level < cap)');
});

test('one precision select replaces the Enhanced and Rotated checkboxes', () => {
    assert.match(src, /\['oqe', C\.tf\('models\.oq\.precision_oqe', 'oQe \(enhanced\)'\)\]/);
    assert.match(src, /\['oqh', C\.tf\('models\.oq\.precision_oqh', 'oQh \(high precision\)'\)\]/);
    assert.match(src, /selPrec\.value = 'oqe';/, 'default is oQe, like classic');
    assert.doesNotMatch(src, /Enhanced quantization \(oQe\)/, 'old checkbox is gone');
    assert.doesNotMatch(src, /Rotated codes \(oQh\)/, 'old checkbox is gone');
    assert.doesNotMatch(src, /\bcbEnh\b|\bcbHadamard\b/);
});

test('level labels carry the precision suffix (classic oqLevelLabel)', () => {
    assert.match(src,
        /const levelLabel = l => 'oQ' \+ l \+ \(\{ oq: '', oqe: 'e', oqh: 'h' \}\[selPrec\.value\] \|\| ''\);/);
});

test('a closed oQh gate disables the option and snaps the pick back to oQe', () => {
    const fn = src.slice(src.indexOf('function gatePrecision(m) {'),
        src.indexOf('function updateConditional() {'));
    assert.match(fn, /const ok = oqhSupported\(m, parseFloat\(selLevel\.value\)\);/);
    assert.match(fn, /opt\.disabled = !ok;/);
    assert.match(fn, /if \(!ok && selPrec\.value === 'oqh'\) \{\s*selPrec\.value = 'oqe';/);
});

test('gate runs on model change and on level change, after the level rebuild', () => {
    const uc = src.slice(src.indexOf('function updateConditional() {'),
        src.indexOf('QG.fetchJson(`${API}/admin/api/oq/models`)'));
    const snap = uc.indexOf("selLevel.value = levels.map(String).includes(keep) ? keep : '4';");
    const gate = uc.indexOf('gatePrecision(m);');
    assert.ok(snap > 0 && gate > snap,
        'updateConditional must gate after the level list is rebuilt');
    assert.match(src,
        /if \(m && m\.model_type === 'deepseek_v41' && selLevel\.value === '4'\)\s*selSens\.value = '';\s*gatePrecision\(m\);/);
});

test('payload follows classic startOQQuantization', () => {
    const pl = src.slice(src.indexOf('const prec = selPrec.value;'),
        src.indexOf('QG.postJson(`${API}/admin/api/oq/start`'));
    assert.match(pl, /if \(prec !== 'oq'\) \{\s*payload\.enhanced = true;/);
    assert.match(pl,
        /payload\.hadamard = prec === 'oqh' &&\s*oqhSupported\(m, parseFloat\(selLevel\.value\)\);/,
        'the flag must be gated by the DTO rule, never sent naked');
    assert.match(pl, /if \(payload\.hadamard\) payload\.search_helpers = \[\.\.\.helpers\.picked\];/);
    assert.strictEqual((src.match(/payload\.hadamard =/g) || []).length, 1);
});

test('search helpers: endpoint, stale-pick pruning, 15 s poll only while shown', () => {
    assert.match(src, /QG\.fetchJson\(`\$\{API\}\/admin\/api\/oq\/search-helpers`\)/);
    assert.match(src,
        /if \(!helpers\.rows\.some\(h => h\.node_id === id && h\.available\)\)\s*helpers\.picked\.delete\(id\);/);
    assert.match(src,
        /if \(!document\.hidden && host\.offsetParent && selPrec\.value === 'oqh'\s*&& !start\.disabled\) loadHelpers\(\);\s*\}, 15000\);/);
    assert.match(src, /const show = selPrec\.value === 'oqh' && helpers\.rows\.length > 0;/);
});

test('estimate stays hadamard-free (classic oqRefreshEstimate sends no such param)', () => {
    assert.doesNotMatch(src, /estimate[^;]*hadamard/i);
});
