/* Undefined-name scan 2026-12-15 (ESLint no-undef over static/*.js): pins
for the four real hits. Each one was a bare name with no definition in
reach, so the branch that used it threw or silently did nothing. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', f), 'utf8');

test('editor: the external-engine section note is defined where it is used', () => {
    const src = rd('uplift_mmeditor_fields.js');
    assert.match(src, /const eeNote = \(\) => \{/);
    assert.ok(src.indexOf('const eeNote = ') < src.indexOf('sect.__body.append(eeNote())'),
        'defined before the first section uses it');
    assert.match(src, /C\.tf\('modal\.model_settings\.external_engine_section_note',/);
});

test('patches: the stored-diff viewer exists for the version label and chips', () => {
    const src = rd('uplift_patches.js');
    assert.match(src, /^async function ptShowDiff\(id, v\) \{/m);
    assert.match(src, /origin\.onclick = \(\) => ptShowDiff\(/);
    assert.match(src, /\/uplift\/api\/patches\/diff\/\$\{encodeURIComponent\(id\)\}/);
    // server text goes in as text, never as markup
    const fn = src.slice(src.indexOf('async function ptShowDiff'), src.indexOf('/* ---- add flow'));
    assert.doesNotMatch(fn, /innerHTML/);
});

test('voices: the direct-landing model fallback uses the state API base', () => {
    const src = rd('uplift_voices.js');
    assert.match(src, /D\.fetchJson\(`\$\{S\.API\}\/admin\/api\/models`\)/);
    assert.doesNotMatch(src, /`\$\{API\}\//, 'this file has no bare API binding');
});

test('core: a model row has one waiting key (the queued-request list)', () => {
    const src = rd('core.js');
    const block = src.slice(src.indexOf('models: (Array.isArray(a.models)'), src.indexOf('generating: (Array.isArray(m.generating)'));
    assert.strictEqual((block.match(/^\s+waiting:/gm) || []).length, 1);
});
