/* UP-72: Transformers engine surfaces (upstream #5844). Source-shape pins:
the integrations card mirrors classic's endpoints and gates, the editor's
non-LLM branch offers the engine like classic's switch. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { editorSource } = require('./static-src.cjs');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', f), 'utf8');
const HLP = rd('uplift_helper.js'), MED = editorSource();
const card = HLP.slice(HLP.indexOf('function renderTransformersCard('), HLP.indexOf('/* UP-26(3)'));

test('card is fed by the global-settings GET and rendered after the Splash card', () => {
    assert.match(HLP, /trx = \(gs\.external_engines \|\| \{\}\)\.transformers \|\| null;/);
    assert.match(HLP, /box\.append\(exCard\);\s*renderTransformersCard\(box, integ, trx\);/);
});

test('runtime and latest-package actions hit classic endpoints', () => {
    assert.match(card, /request\('POST', '\/download'\)/);
    assert.match(card, /request\('DELETE', ''\)/);
    assert.match(card, /request\('POST', '\/latest\/download'\)/);
    assert.match(card, /request\('DELETE', '\/latest'\)/);
    assert.match(card, /\/admin\/api\/transformers-runtime\/latest\/pypi/);
    // removing needs a confirm, like classic
    assert.strictEqual((card.match(/window\.confirm\(trxKey\('(latest_)?remove_confirm'/g) || []).length, 2);
});

test('switches save one bare key each and gate like classic', () => {
    assert.match(card, /D\.postJson\(`\$\{API\}\/admin\/api\/global-settings`, \{ \[key\]: cb\.checked \}\)/);
    assert.match(card, /cb\.disabled = TRX\.busy \|\| \(!integ\[key\] && !canEnable\);/);
    assert.match(card, /const canRun = rt\.state === 'installed' \|\| !!st\.torch_version;/);
});

test('polls only while a download runs and stops when the panel is gone', () => {
    assert.match(card, /if \(!installing \|\| TRX\.polling\) return;/);
    assert.match(card, /if \(!card\.isConnected\) return;/);
    assert.match(card, /\}, 1000\);/);
});

test('restart strip appears only when the server asks for it', () => {
    assert.match(card, /if \(st\.restart_required \|\| latest\.restart_required\) \{/);
    assert.match(card, /\/uplift\/api\/restart-server/);
});

test('editor: non-LLM models get the engine row with classic hint and reason', () => {
    const nl = MED.slice(MED.indexOf("const nlEngines = m.external_engines || [];"),
        MED.indexOf('if (m.embedding_audio_supported) {'));
    assert.match(nl, /const usable = nlEngines\.find\(e => e\.compatible\);/);
    assert.match(nl, /seBind\('select', 'external_engine', \{/);
    assert.match(nl, /C\.tf\('modal\.model_settings\.transformers_engine_hint',/);
    assert.match(nl, /if \(!usable\) \{/);
});

test('editor: an incompatible engine with a draft_repo offers its download', () => {
    assert.match(MED, /const eng = sel \|\| eeList\[0\];\s*const repo = eng && !eng\.compatible \? \(eng\.draft_repo \|\| ''\) : '';/);
    assert.match(MED, /D\.postJson\(`\$\{API\}\/admin\/api\/hf\/download`, \{ repo_id: repoId \}\)/);
});
