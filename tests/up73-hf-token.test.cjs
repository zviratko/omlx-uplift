/* UP-73: the Hugging Face token is stored once in Server Settings
(upstream #5974). Source-shape pins for the three surfaces: the settings
row saves one key directly, the downloader sends no token and moves an old
browser copy to the server once, the uploader validates the stored token. */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const rd = f => fs.readFileSync(path.join(__dirname, '..', 'omlx_uplift', 'static', f), 'utf8');
const GSY = rd('uplift_gsys.js'), DL = rd('uplift_downloader.js'),
      MO = rd('uplift_modelsops.js'), HTML = rd('index.html');

test('settings row: direct one-key save, set and clear', () => {
    assert.match(GSY, /GLUE\.postJson\(`\$\{API\}\/admin\/api\/global-settings`, \{ hf_token: tok \}\)/);
    assert.match(GSY, /clr\.onclick = \(\) => save\(''\);/);
    assert.match(GSY, /inp\.onchange = \(\) => \{ const v = inp\.value\.trim\(\); if \(v\) save\(v\); \};/);
    assert.match(GSY, /inp\.placeholder = hf\.token_set\s*\? C\.tf\('settings\.model\.hf_token_saved', 'Saved'\)/);
    // the input is disabled while the save runs (visible feedback)
    assert.match(GSY, /inp\.disabled = true; clr\.disabled = true;/);
});

test('downloader: no token field, every HF call relies on the stored token', () => {
    assert.doesNotMatch(HTML, /id="dl-token"/);
    assert.doesNotMatch(DL, /\$\('dl-token'\)|D\.\$\('dl-token'\)/);
    assert.match(DL, /function dlToken\(\) \{ return ''; \}/);
    assert.doesNotMatch(DL, /localStorage\.setItem\('uplift\.hf_token'/,
        'the browser must never store the HF token again');
});

test('downloader: an old browser copy moves to the server once, then is deleted', () => {
    const fn = DL.slice(DL.indexOf('function migrateBrowserHfToken() {'),
        DL.indexOf('function dlSize('));
    assert.match(fn, /if \(isSet\) \{ done\(\); return; \}/, 'server token wins, browser copy dropped');
    assert.match(fn, /DG\.postJson\(`\$\{API\}\/admin\/api\/global-settings`, \{ hf_token: local \}\)/);
    assert.match(fn, /localStorage\.removeItem\('uplift\.hf_token'\)/);
    assert.match(DL, /migrateBrowserHfToken\(\);/);
});

test('uploader: validates the stored token with an empty body, links to Settings', () => {
    assert.match(MO, /QG\.postJson\(`\$\{API\}\/admin\/api\/upload\/validate-token`, \{\}\)/);
    assert.match(MO, /C\.tf\('models\.uploader\.validated', 'Authenticated as \{username\}'\)/);
    assert.match(MO, /location\.hash = 'settings\/global';/);
    const start = MO.slice(MO.indexOf('/admin/api/upload/start'), MO.indexOf('readme_source_path'));
    assert.doesNotMatch(start, /hf_token/, 'upload start sends no token');
});
